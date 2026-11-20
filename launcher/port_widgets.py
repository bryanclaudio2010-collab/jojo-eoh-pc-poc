"""Launcher widgets on Tk in a bold comic-panel look: square cards with thick borders and a hard
shadow, switches, a slider and buttons with sharp corners. Edges are anti-aliased: the shapes are
drawn with PIL at four times the size and scaled down (Tk's canvas draws them jagged). The colours
come from the launcher's THEME (`colors`)."""
import math
from PIL import Image, ImageDraw, ImageTk

SCALE = 4
_cache = {}


def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _photo(key, build):
    if key not in _cache:
        _cache[key] = ImageTk.PhotoImage(build())
    return _cache[key]


def rounded_image(width, height, radius, fill, background, outline=None, border=1):
    """A rounded rectangle (anti-aliased) on `background`, with a border `border` pixels wide."""
    def build():
        w, h, r, b = width * SCALE, height * SCALE, radius * SCALE, border * SCALE
        image = Image.new('RGB', (w, h), _rgb(background))
        draw = ImageDraw.Draw(image)
        if outline:
            draw.rounded_rectangle((0, 0, w - 1, h - 1), r, fill=_rgb(outline))
            draw.rounded_rectangle((b, b, w - 1 - b, h - 1 - b), max(0, r - b), fill=_rgb(fill))
        else:
            draw.rounded_rectangle((0, 0, w - 1, h - 1), r, fill=_rgb(fill))
        return image.resize((width, height), Image.LANCZOS)
    return _photo(('round', width, height, radius, fill, background, outline, border), build)


class Card:
    """A square panel with a thick border and a hard shadow; widgets go into `inner` (a frame, grid columns
    0 = label, 1 = control)."""

    def __init__(self, tk, parent, colors, px, title=None, font=None):
        self.colors, self.px = colors, px
        self.border = max(2, px(2))
        self.shadow = max(3, px(5))
        self.pad = px(20)
        bg, card = colors['surface'], colors['card']
        self.canvas = tk.Canvas(parent, bg=bg, highlightthickness=0, bd=0, height=10)
        self.inner = tk.Frame(self.canvas, bg=card)
        self.inner.columnconfigure(1, weight=1)
        self.window = self.canvas.create_window(self.pad, self.pad - px(4), window=self.inner, anchor='nw')
        self.canvas.bind('<Configure>', self._draw)
        self.inner.bind('<Configure>', self._fit)
        self._fit_pending = False
        self.refit()
        if title:
            tk.Label(self.inner, text=title.upper(), bg=card, fg=colors['highlight'], font=font, anchor='w').grid(
                row=0, column=0, columnspan=4, sticky='w', pady=(0, px(6)))

    def refit(self):
        """Measure the content again once Tk is idle (the inner frame only reports its size while it
        is shown, so new content cannot wait for that)."""
        if not self._fit_pending:
            self._fit_pending = True
            self.canvas.after_idle(self._fit)

    def _fit(self, _event=None):
        self._fit_pending = False
        height = self.inner.winfo_reqheight() + 2 * self.pad - self.px(6) + self.shadow
        if int(self.canvas['height']) != height:
            self.canvas.configure(height=height)

    def _draw(self, _event=None):
        c, colors = self.canvas, self.colors
        w, h, b, d = c.winfo_width(), c.winfo_height(), self.border, self.shadow
        if w < 4 * d or h < 4 * d:
            return
        c.itemconfigure(self.window, width=w - 2 * self.pad - d)
        self.refit()  # text wraps differently at a new width
        c.delete('bg')
        # The shadow (offset down and right), the border, the card.
        c.create_rectangle(d, d, w, h, fill=colors['shadow'], outline='', tags='bg')
        c.create_rectangle(0, 0, w - d, h - d, fill=colors['line'], outline='', tags='bg')
        c.create_rectangle(b, b, w - d - b, h - d - b, fill=colors['card'], outline='', tags='bg')
        c.tag_lower('bg')


class Toggle:
    """An on/off switch bound to a BooleanVar."""

    def __init__(self, tk, parent, variable, colors, px, background=None):
        self.var, self.colors = variable, colors
        self.w, self.h = px(40), px(22)
        self.bg = background or colors['card']
        self.canvas = tk.Canvas(parent, width=self.w, height=self.h, bg=self.bg, highlightthickness=0, bd=0,
                                cursor='hand2')
        self.canvas.bind('<Button-1>', lambda _e: self.var.set(not self.var.get()))
        self.var.trace_add('write', lambda *_a: self.draw())
        self.draw()

    def draw(self):
        c, colors, on = self.canvas, self.colors, bool(self.var.get())
        c.delete('all')
        track = colors['accent'] if on else colors['track']
        c.create_image(0, 0, anchor='nw', image=rounded_image(self.w, self.h, 3, track, self.bg))
        d = self.h - 8
        knob = rounded_image(d, d, 2, colors['knob_on'] if on else colors['knob'], track)
        c.create_image(self.w - 4 - d if on else 4, 4, anchor='nw', image=knob)

    def grid(self, **kw):
        self.canvas.grid(**kw)

    def pack(self, **kw):
        self.canvas.pack(**kw)


class Slider:
    """A horizontal slider bound to a StringVar holding a number; shows the value next to it.
    log=True spaces the range logarithmically (a wide range stays fine to set near its low end);
    entry=True makes the value a box the number can be typed into (clamped to the range)."""

    def __init__(self, tk, parent, variable, low, high, step, colors, px, font, fmt='{:.2f}', width=320,
                 log=False, entry=False, suffix='×'):
        self.var, self.low, self.high, self.step, self.fmt, self.log = variable, low, high, step, fmt, log
        self.suffix = suffix
        self.colors, self.px = colors, px
        self.frame = tk.Frame(parent, bg=colors['card'])
        self.w, self.h = px(width), px(26)
        self.canvas = tk.Canvas(self.frame, width=self.w, height=self.h, bg=colors['card'], highlightthickness=0,
                                bd=0, cursor='hand2')
        self.canvas.pack(side='left')
        if entry:
            box = tk.Entry(self.frame, textvariable=variable, width=6, font=font, bg=colors['card_hi'], fg=colors['text'],
                           insertbackground=colors['text'], relief='flat', highlightthickness=1,
                           highlightbackground=colors['card_hi'], highlightcolor=colors['accent'])
            box.pack(side='left', padx=(px(12), 0), ipady=2)
            for sequence in ('<Return>', '<FocusOut>'):
                box.bind(sequence, lambda _e: self.var.set(self.fmt.format(self.value())))
            self.label = tk.Label(self.frame, bg=colors['card'], fg=colors['muted'], font=font, text='×')
        else:
            self.label = tk.Label(self.frame, bg=colors['card'], fg=colors['text'], font=font, width=6, anchor='w')
        self.label.pack(side='left', padx=(px(12) if not entry else px(4), 0))
        self.entry = entry
        for sequence in ('<Button-1>', '<B1-Motion>'):
            self.canvas.bind(sequence, self._pick)
        self.var.trace_add('write', lambda *_a: self.draw())
        self.draw()

    def value(self):
        try:
            return min(self.high, max(self.low, float(self.var.get())))
        except ValueError:
            return self.low

    def _pick(self, event):
        r = self.h // 2
        f = min(1.0, max(0.0, (event.x - r) / max(1, self.w - 2 * r)))
        if self.log:
            v = self.low * (self.high / self.low) ** f
            v = round(v, 2) if v < 1 else round(v, 1) if v < 10 else round(v)
        else:
            v = self.low + f * (self.high - self.low)
            v = round(round(v / self.step) * self.step, 4)
        self.var.set(self.fmt.format(min(self.high, max(self.low, v))))

    def draw(self):
        c, colors = self.canvas, self.colors
        c.delete('all')
        r, y = self.h // 2, self.h // 2
        t = max(2, self.px(4))
        f = math.log(self.value() / self.low) / math.log(self.high / self.low) if self.log             else (self.value() - self.low) / (self.high - self.low)
        x = r + f * (self.w - 2 * r)
        c.create_line(r, y, self.w - r, y, fill=colors['track'], width=t, capstyle='butt')
        c.create_line(r, y, x, y, fill=colors['accent'], width=t, capstyle='butt')
        d = self.px(18)
        c.create_image(x, y, image=rounded_image(d, d, 2, colors['knob_on'], colors['card'], colors['accent'],
                                                 border=max(2, self.px(3))))
        if not self.entry:
            self.label.configure(text=self.fmt.format(self.value()) + self.suffix)

    def grid(self, **kw):
        self.frame.grid(**kw)

    def lift(self):
        self.frame.lift()


class PillButton:
    """A button with sharp corners and a thick border; kind 'primary' (the accent), 'secondary' or 'ghost'.
    configure(state=, text=)."""

    def __init__(self, tk, parent, text, command, colors, px, font, kind='secondary', background=None,
                 padding=(18, 9), icon=None, icon_font=None):
        self.tk, self.colors, self.px, self.font, self.kind = tk, colors, px, font, kind
        self.command, self.text, self.icon, self.icon_font = command, text, icon, icon_font
        self.bg = background or colors['card']
        self.padding = padding
        self.state, self.hover = 'normal', False
        self.canvas = tk.Canvas(parent, bg=self.bg, highlightthickness=0, bd=0, cursor='hand2')
        self.canvas.bind('<Enter>', lambda _e: self._hover(True))
        self.canvas.bind('<Leave>', lambda _e: self._hover(False))
        self.canvas.bind('<ButtonRelease-1>', self._click)
        self.draw()

    def _hover(self, inside):
        self.hover = inside
        self.draw()

    def _click(self, event):
        if self.state == 'normal' and 0 <= event.x < self.canvas.winfo_width() and \
                0 <= event.y < self.canvas.winfo_height() and self.command:
            self.command()

    def configure(self, **kw):
        if 'state' in kw:
            self.state = kw['state']
        if 'text' in kw:
            self.text = kw['text']
        self.draw()

    config = configure

    def draw(self):
        import tkinter.font as tkfont
        c, colors = self.canvas, self.colors
        font = tkfont.Font(font=self.font)
        label = self.text
        text_w = font.measure(label)
        icon_w = 0
        if self.icon:
            icon_w = tkfont.Font(font=self.icon_font).measure(self.icon) + self.px(10)
        w = text_w + icon_w + 2 * self.px(self.padding[0])
        h = font.metrics('linespace') + 2 * self.px(self.padding[1])
        c.configure(width=w, height=h, cursor='hand2' if self.state == 'normal' else 'arrow')
        c.delete('all')
        disabled = self.state != 'normal'
        line = None
        if self.kind == 'primary':
            fill = colors['accent_hi'] if self.hover and not disabled else colors['accent']
            fg, line = colors['on_accent'], (colors['highlight'] if self.hover and not disabled else None)
            if disabled:
                fill, fg = colors['track'], colors['muted']
        elif self.kind == 'ghost':
            fill = colors['card_hi'] if self.hover and not disabled else self.bg
            fg = colors['muted'] if disabled else (colors['text'] if self.hover else colors['muted'])
        else:
            fill = colors['button_hi'] if self.hover and not disabled else colors['button']
            fg = colors['muted'] if disabled else colors['text']
            line = colors['accent'] if self.hover and not disabled else colors['button_line']
        c.create_image(0, 0, anchor='nw', image=rounded_image(w, h, 3, fill, self.bg, line, border=max(2, self.px(2))))
        x = w // 2 - (text_w + icon_w) // 2
        if self.icon:
            c.create_text(x, h // 2, text=self.icon, anchor='w', fill=fg, font=self.icon_font)
            x += icon_w
        c.create_text(x, h // 2, text=label, anchor='w', fill=fg, font=self.font)

    def pack(self, **kw):
        self.canvas.pack(**kw)

    def grid(self, **kw):
        self.canvas.grid(**kw)

    def lift(self):
        self.canvas.lift()
