# Runtime de áudio do Eyes of Heaven no Windows

## Diagnóstico

O checkout de referência estava no commit `6fe278f`. Os logs de 30 FPS e de 60 FPS do checkout anterior registram WASAPI, portas de 256 frames e inicialização de AJM. A porta MAIN recebe PCM F32 de oito canais, a BGM recebe F32 estéreo e a porta de controle recebe F32 mono. A 48 kHz, cada entrega representa 5,33 ms. Esses logs confirmam o formato e a topologia, mas não localizam uma interrupção audível por si próprios.

O AudioOut antigo abria um dispositivo lógico SDL por porta. Cada fila fazia seu próprio controle de profundidade e injetava silêncio antes do PCM real quando o nível caía abaixo de um bloco. Isso podia intercalar silêncio em uma porta enquanto as demais continuavam tocando. O código ignorava o retorno da escrita na SDL, permitia crescimento da fila e esperava pelo próximo período com o mutex da porta tomado. Entre consultar um handle e adquirir o mutex da porta, outra thread podia fechar e reabrir o mesmo slot. A nova abertura zerava o mutex antigo, e os acessos ao horário da última saída e ao estado da porta tinham leituras sem sincronização equivalente.

AJM executava cada lote inteiro na chamada de submissão, sob um lock global a todos os contextos. Um lote longo podia atrasar os outros produtores de PCM e a própria thread que iniciou a decodificação. O código também aceitava que um contexto consumisse um ID de lote de outro. Essas são falhas verificadas na implementação anterior. O peso de cada uma nos cortes relatados depende dos testes de reprodução.

## Contrato do executável

O parser de SELF e o vinculador do projeto leram o EBOOT local de **CUSA04909 EU 1.00**, SHA-256 `faad64688f5ac9dd63c998e0db509ba8cb4e4d527fd7e389cbd3f259d4b4eac1`. O arquivo de origem foi aberto somente para leitura. O vinculador normaliza os sufixos das bibliotecas conforme `scripts/link_modules.py`.

| Biblioteca | NID no EBOOT | Símbolo |
|---|---|---|
| AudioOut | `JfEPXVxhFqA#c#c` | Init |
| AudioOut | `ekNvsT22rsY#c#c` | Open |
| AudioOut | `s1--uE9mBFw#c#c` | Close |
| AudioOut | `QOQtbeDqsT4#c#c` | Output |
| AudioOut | `w3PdaSTSwGE#c#c` | Outputs |
| AudioOut | `b+uAV89IlxE#c#c` | SetVolume |
| AudioOut | `GrQ9s4IrNaQ#c#c` | GetPortState |
| AudioOut | `wVwPU50pS1c#c#c` | SetMixLevelPadSpk |
| AJM | `dl+4eHSzUu4#m#m` | Initialize |
| AJM | `MHur6qCsUus#m#m` | Finalize |
| AJM | `Q3dyFuwGn64#m#m` | ModuleRegister |
| AJM | `Wi7DtlLV+KI#m#m` | ModuleUnregister |
| AJM | `AxoDrINp4J8#m#m` | InstanceCreate |
| AJM | `RbLbuKv8zho#m#m` | InstanceDestroy |
| AJM | `dmDybN--Fn8#m#m` | BatchJobControlBufferRa |
| AJM | `ElslOCpOIns#m#m` | BatchJobRunBufferRa |
| AJM | `fFFkk0xfGWs#m#m` | BatchStartBuffer |
| AJM | `-qLsfDAywIY#m#m` | BatchWait |

O EBOOT analisado declara `libSceAudiodec` sem símbolo importado por essa biblioteca. A tabela não contém NGS, NGS2, Audio3d nem AvPlayer. As strings `nuccCriAdx2Manager.cpp` e `CriManaSofdecDecoderConfig_PS4` corroboram o uso de CRI ADX2 e Sofdec2. Esse middleware continua compondo as vozes e produzindo o PCM do título. Os locks, relógios e eventos de uso geral continuam vindo do runtime existente. AJM mantém ATRAC9 e MP3. Os logs anteriores registram inicialização de ATRAC9. MP3 é uma capacidade do runtime demonstrada com entrada sintética. PCM intercalado F32 e S16 é tratado em AudioOut. A classificação de todas as amostras dos bancos de som não foi necessária para definir esse contrato.

## Referências e decisões

| Projeto e revisão | Decodificação e mixagem | Saída, filas e escalonamento | Aplicação a este port |
|---|---|---|---|
| [PS4 Core](https://github.com/HayatoG/ps4_core/tree/404c589) | AJM síncrono, LibAtrac9 e módulo MP3 separado sobre FFmpeg. | SDL3 por porta. A cadência por relógio, o mínimo móvel da fila e a reposição de silêncio ficam em AudioOut. | Compatibilidade de formatos e o papel da cadência de entrega. |
| [Bloodborne PC](https://github.com/deadinside28/bloodborne_pc/tree/0fc2921) | Lotes síncronos de ATRAC9. MP3 e AAC são recusados nesse commit. A mixagem de vozes ocorre antes da entrega a AudioOut. | SDL3 por porta com lock de tabela e lock de porta. O fechamento destrói o stream SDL correspondente. | Ciclo de vida das portas e contrato de PCM. |
| [Bloodborne Recomp](https://github.com/bloodborne-native/bloodborne-recomp/tree/120424b) | `tools/recomp/imports.py` prepara os imports. O runtime de áudio está no projeto consumidor. | O recompilador entrega o código ao runtime carregador. A árvore examinada não implementa filas ou um backend de áudio. | Separação entre import do guest e implementação do host. |
| [God of War III PC](https://github.com/BryanBossman/gow3_pc/tree/26652d3) | LibAtrac9 e MP3, com decodificação síncrona. AudioOut respeita o PCM já agrupado pelo jogo para música, vozes e efeitos. | SDL3 por porta, normalização de canais, clock de portas, testes de abertura e caminho de dispositivo indisponível. | Casos de teste de formato, dispositivo indisponível e múltiplas portas. |
| [inFAMOUS Second Son PC](https://github.com/HayatoG/iss_pc/tree/558e3f5) | AudioOut e AJM HLE, LibAtrac9 e MP3 via FFmpeg. Sem módulo de firmware para essas duas bibliotecas. | Streams SDL3 por porta e tratamento específico de saída no alto-falante do controle. AJM processa na submissão. | Separação entre ganho por canal, formato da fonte e roteamento do controle. |
| [ICO Recomp](https://github.com/feanor-noldorin/ico-recomp/tree/72acad5) e [ps3recomp usado pelo projeto](https://github.com/feanor-noldorin/ps3recomp/tree/c83ecfe9c0eb9838b7642c67d74a32c845f75dc6) | Mixer `cellAudio` de PS3 agrega portas do guest. A pipeline recompila os overlays SPU de DSP e `flashATRAC`. O HLE `cellAdecAtrac3p` é um stub. A música funciona, com efeitos ainda ausentes segundo o projeto. | Thread dedicada com ring de portas e WASAPI por eventos no Windows. O caminho SDL2 limita o alvo de fila. Métricas separam falta de dados do guest e falta de dados do dispositivo. | Mixer central e testes de ring. O contrato de PS3 e os overlays permanecem específicos daquela plataforma. |
| [The Last Guardian PC](https://github.com/HayatoG/tlg_pc/tree/87f1d0c) | O próprio título usa sndx → NGS2 → AudioOut. O código HLE no commit oferece sampler PCM/VAG/HEVAG/ATRAC9, racks, efeitos, submix e mastering. `TLG_NGS2=native` seleciona o módulo de firmware como alternativa. | Renderiza grains multicanal para AudioOut e entrega via SDL3. A documentação mais antiga descreve a rota por firmware como necessária. | Separar o mixer de middleware da saída do dispositivo. A ABI verificada do JoJo não exige NGS2. |

Entre os ports PS4 examinados, o HLE do TLG tem a divisão mais completa entre sampler, buses e saída. Para portas de PCM já mixadas pelo guest, o envio de todas as portas a um único dispositivo do ICO oferece o modelo mais próximo do necessário. Os ports PS4 da mesma família que usam SDL por porta têm uma cadência compatível com a ABI, mas deixam cada fila e stream lidar separadamente com uma interrupção. A fila limitada de PCM e a sincronização por demanda da saída são implementadas aqui no próprio runtime. A organização por contexto de AJM segue o comportamento observável da interface, com FIFO, conclusão, espera e encerramento explícitos.

O backend escolhido é **SDL3 usando WASAPI no Windows**, com um dispositivo lógico padrão e um stream F32 de 48 kHz. SDL já é dependência do port e é a responsável por conversão para o formato do endpoint e migração de dispositivo padrão. WASAPI direto daria controle sobre `IAudioClient`, eventos e períodos do endpoint ao custo de manter inicialização COM, negociação de formatos e reconexão no projeto. XAudio2 oferece source voices e submix próprios, enquanto a ABI do jogo já fornece PCM mixado e exige cadência de entregas por porta. [Contrato do dispositivo padrão SDL](https://wiki.libsdl.org/SDL3/SDL_OpenAudioDevice) · [WASAPI](https://learn.microsoft.com/en-us/windows/win32/coreaudio/wasapi) · [XAudio2](https://learn.microsoft.com/en-us/windows/win32/xaudio2/xaudio2-introduction)

Os repositórios PS4 citados trazem GPL v2 no arquivo de licença, com termos adicionais indicados nos próprios projetos quando aplicáveis. ICO e a revisão correspondente do ps3recomp trazem MIT. A implementação acrescentada usa código próprio e mantém as dependências SDL3, LibAtrac9 e FFmpeg. Os projetos de referência foram consultados fora da árvore do JoJo.

## Fluxo implementado

1. O guest submete comandos AJM. Um worker FIFO por contexto inicializado decodifica para os buffers emprestados do guest. O lote e seu status são publicados antes da resposta de `BatchWait`. Cabe ao chamador manter PCM, entrada e sidebands vivos até a conclusão. A inicialização do LibAtrac9 reescreve tabelas globais e toma um lock exclusivo, enquanto workers podem decodificar com lock de leitura.
2. O middleware do jogo combina as vozes e entrega blocos PCM a AudioOut. A camada de compatibilidade valida os handles e conserva o estado das portas. Uma chamada em lote usa um único relógio monotônico e libera o lock de tabela antes da espera. A fase é reancorada após um atraso para limitar rajadas. A profundidade da fila corrige lentamente a deriva de relógio, no máximo cerca de 0,78% por período.
3. O produtor converte S16 ou F32 para float, aplica o ganho por canal e traduz a ordem legada de oito canais. O mixer usa stereo, 5.1 ou 7.1 e mantém as portas separadas em rings de leitura e escrita atômicas. A capacidade por porta absorve rajadas, enquanto o alvo inicial depende do grain e do quantum do dispositivo. A 256 frames com quantum de 512, o alvo é 768 frames, ou cerca de 16 ms, mais a latência do endpoint.
4. O callback de saída soma as portas já abastecidas e entrega um único bloco à SDL. Um underrun esmaece a porta afetada e exige uma nova pré-carga enquanto as demais continuam. O overflow contabiliza a perda e descarta o bloco novo inteiro. Os picos fora da faixa F32 do endpoint são limitados e contabilizados. O callback não toma o lock das APIs do guest, não escreve logs ou dumps e não aloca memória própria. A SDL continua responsável pelo buffer e pela conversão do seu stream.
5. A thread de supervisão tenta reabrir a saída quando ela falha na inicialização, sofre erro de escrita ou deixa de pedir dados por dois segundos. Em trocas normais do dispositivo padrão, a SDL mantém o dispositivo lógico e migra a saída. A thread encerra o stream antes de liberar os rings. Handles antigos deixam de apontar para a nova instância da porta enquanto a geração é distinta.

O AudioOut mantém `BB_AUDIO=none` para testes sem dispositivo e os formatos existentes de `BB_AUDIO_DUMP`. A implementação experimental anterior de `BB_PREP_AUDIO=p` e `BB_PREP_AUDIO=m` deixou de controlar a saída de áudio. O runtime global de pausa do guest e as rotas de vídeo continuam como estavam. A configuração inicial `BB_SPEAKERS=stereo|5.1|7.1` tem precedência sobre a detecção do endpoint. Em migrações, a SDL converte o layout escolhido na inicialização para o novo dispositivo.

## Diagnóstico e testes

- `BB_AUDIO_STATS=1` emite a cada cinco segundos a profundidade observada, frames submetidos, consumidos, ausentes e descartados, underruns, limitação, períodos atrasados do produtor, erros de saída e pico de tempo do callback. Os totais de portas são somados. `max queue` é a maior fila entre as portas no instante da leitura.
- `BB_AUDIO_TRACE=1` registra a inicialização dos decodificadores, jobs com retorno não nulo e falhas de leitura de áudio. O relatório do runtime separa frames ATRAC9, frames MP3 e erros de codec.
- `python tests/run_audio_tests.py` roda o mixer, o backend dummy da SDL e as APIs de compatibilidade sem Vulkan. Com o executável FFmpeg instalado, gera e decodifica um tom MP3. `--native` inclui o dispositivo padrão.
- `BB_JOJO_NATIVE60=1` e `BB_JOJO_NATIVE60=0` selecionam os perfis já existentes para a comparação. `BB_JOJO_FRAME_LOG=1` ajuda a conferir a cadência.

### Validação de componentes

- A build completa MSYS2 CLANG64, com PGO e LTO desativados, produziu `bb-probe.exe`, `bb-play.exe` e `bb-gpu-capabilities.exe`. O checkout limpo precisou materializar o submódulo FSR com caminhos longos e finais LF antes de aplicar os patches de build já versionados.
- O harness aprovou conversão S16 e F32, layouts 2.0/5.1/7.1, mistura de 25 portas, fechamento e reabertura, rejeição de handle obsoleto, falta e excesso de dados, descarte controlado e produção/consumo concorrentes por 512 blocos.
- AJM decodificou um frame sintético válido de ATRAC9 e seis frames do tom MP3 sintético, com zero falhas de codec. A suíte também verificou isolamento de IDs entre contextos e rejeição de um lote já consumido.
- A saída SDL dummy recuperou a inicialização após falha provocada. No Windows, o teste WASAPI abriu, consumiu PCM, encerrou e reabriu a saída em F32 estéreo a 48 kHz, com quantum de 480 frames. Esse teste mediu entrega ao endpoint.
- A suíte existente de preparação e vinculação do EBOOT passou em 18 testes.

### Validação no jogo

A primeira sessão automatizada a 60 FPS ficou no carregamento com o Iggy. Ela usava um save de teste anterior e chamava `run.py` sem a identidade local usada pelo launcher. A segunda sessão usou um save novo e `BB_OFFLINE_NPID=1`, passou pela tela inicial e chegou ao menu de história. Como as duas condições mudaram juntas, esse teste não isolou a causa do bloqueio.

Na segunda sessão, 34 amostras completas da telemetria registraram zero underruns, frames ausentes, descartes e erros de escrita. Até a última amostra, o endpoint recebeu 8.944.800 frames. A maior fila observada entre as portas foi de 1.056 frames e o maior pico registrado do callback foi 0,065 ms. Após os dez primeiros segundos, as janelas de medição ficaram entre 59,99 e 60,01 atualizações por segundo.

Os contadores verificam a entrega ao WASAPI. Depois de receber a build, o usuário confirmou a correção do bug de áudio que havia relatado. A sessão automatizada descrita aqui cobriu a inicialização e o menu a 60 FPS. A comparação automatizada em combate a 30 FPS segue pendente.

### Build portátil entregue

A pasta contém `PS4Port.exe`, `Play PS4Port.exe`, o runtime e suas DLLs. O launcher em português foi aberto e iniciou o jogo a partir da própria pasta empacotada. O log dessa execução confirmou o perfil de 60 FPS e a saída WASAPI. Um teste isolado confirmou que `Play PS4Port.exe` chama o launcher adjacente com `--play`, encaminha argumentos e devolve o código de saída do processo filho. A configuração portátil aponta para o dump local CUSA04909 e mantém os saves da build na sua própria pasta.

### Arquivos

- Substituído internamente `src/runtime_audio.c`, mantendo a resolução de AudioOut e adicionando o import de ganho do alto-falante do controle.
- Alterado `src/runtime_ajm.c`, com workers, fila, validação de lotes, sincronização e métricas.
- Criados `src/runtime_audio_mixer.c` e `src/runtime_audio_mixer.h` para PCM, rings e mistura.
- Criados `src/runtime_audio_backend.c` e `src/runtime_audio_backend.h` para SDL3, saída padrão, supervisão e métricas.
- Criados `tests/test_audio.c`, `tests/run_audio_tests.py` e este documento. Nenhum arquivo de código fonte foi removido.
