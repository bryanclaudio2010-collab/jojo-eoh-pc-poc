/* libSceRtc: calendar time. A tick is one microsecond since 0001-01-01 00:00
 * (proleptic Gregorian), the PS4 convention; the host clock supplies "now"
 * and the host time zone supplies local time. */
#define _GNU_SOURCE
#include "runtime.h"
#include <stdio.h>
#include <string.h>
#include <time.h>

#define ERR_INVALID_POINTER ((int32_t)0x80B50002)
#define ERR_INVALID_YEAR ((int32_t)0x80B50008)
#define ERR_INVALID_MONTH ((int32_t)0x80B50009)
#define ERR_INVALID_DAY ((int32_t)0x80B5000A)
#define ERR_INVALID_HOUR ((int32_t)0x80B5000B)
#define ERR_INVALID_MINUTE ((int32_t)0x80B5000C)
#define ERR_INVALID_SECOND ((int32_t)0x80B5000D)
#define ERR_INVALID_MICROSECOND ((int32_t)0x80B5000E)
#define UNIX_EPOCH_TICKS UINT64_C(0xdcbffeff2bc000)
#define TICKS_PER_DAY UINT64_C(86400000000)

typedef struct { uint16_t year, month, day, hour, minute, second; uint32_t microsecond; } DateTime;
_Static_assert(sizeof(DateTime)==16,"OrbisRtcDateTime layout");

static int leap(int y) { return (y%4==0 && y%100!=0) || y%400==0; }
static int days_in_month(int y, int m) {
    static const int d[12]={31,28,31,30,31,30,31,31,30,31,30,31};
    return m==2 && leap(y) ? 29 : d[m-1];
}
/* Days since 0001-01-01 (H. Hinnant's days_from_civil, shifted epoch). */
static int64_t days_from_civil(int64_t y, int64_t m, int64_t d) {
    y -= m<=2;
    int64_t era=(y>=0 ? y : y-399)/400;
    int64_t yoe=y-era*400, doy=(153*(m+(m>2 ? -3 : 9))+2)/5+d-1, doe=yoe*365+yoe/4-yoe/100+doy;
    return era*146097+doe-306; /* 0001-01-01 == 0 */
}
static void civil_from_days(int64_t z, int *y, int *m, int *d) {
    z+=306;
    int64_t era=(z>=0 ? z : z-146096)/146097, doe=z-era*146097;
    int64_t yoe=(doe-doe/1460+doe/36524-doe/146096)/365, doy=doe-(365*yoe+yoe/4-yoe/100);
    int64_t mp=(5*doy+2)/153;
    *d=(int)(doy-(153*mp+2)/5+1); *m=(int)(mp<10 ? mp+3 : mp-9); *y=(int)(yoe+era*400+(*m<=2));
}
static int32_t validate(const DateTime *t) {
    if (t->year<1 || t->year>9999) return ERR_INVALID_YEAR;
    if (t->month<1 || t->month>12) return ERR_INVALID_MONTH;
    if (t->day<1 || t->day>days_in_month(t->year,t->month)) return ERR_INVALID_DAY;
    if (t->hour>23) return ERR_INVALID_HOUR;
    if (t->minute>59) return ERR_INVALID_MINUTE;
    if (t->second>59) return ERR_INVALID_SECOND;
    if (t->microsecond>999999) return ERR_INVALID_MICROSECOND;
    return 0;
}
static uint64_t to_tick(const DateTime *t) {
    return (uint64_t)days_from_civil(t->year,t->month,t->day)*TICKS_PER_DAY+
           ((uint64_t)t->hour*3600+(uint64_t)t->minute*60+t->second)*1000000+t->microsecond;
}
static void from_tick(uint64_t tick, DateTime *t) {
    int y,m,d;
    civil_from_days((int64_t)(tick/TICKS_PER_DAY),&y,&m,&d);
    uint64_t us=tick%TICKS_PER_DAY;
    t->year=(uint16_t)y; t->month=(uint16_t)m; t->day=(uint16_t)d;
    t->hour=(uint16_t)(us/3600000000u); t->minute=(uint16_t)(us/60000000u%60); t->second=(uint16_t)(us/1000000u%60);
    t->microsecond=(uint32_t)(us%1000000u);
}
void runtime_guest_realtime(struct timespec *t);
static uint64_t now_utc(void) {
    struct timespec ts; clock_gettime(CLOCK_REALTIME,&ts);
    runtime_guest_realtime(&ts); /* BB_TIME_SCALE */
    return UNIX_EPOCH_TICKS+(uint64_t)ts.tv_sec*1000000u+(uint64_t)ts.tv_nsec/1000u;
}
/* Offset of local time from UTC at the given UTC tick, in microseconds. */
static int64_t local_offset(uint64_t utc) {
    time_t seconds=(time_t)((int64_t)(utc-UNIX_EPOCH_TICKS)/1000000);
#ifdef _WIN32
    return (int64_t)compat_utc_offset(seconds)*1000000;
#else
    struct tm local;
    localtime_r(&seconds,&local);
    return (int64_t)local.tm_gmtoff*1000000;
#endif
}

static ABI int32_t rtc_current_local(DateTime *t) {
    if (!t) return ERR_INVALID_POINTER;
    uint64_t utc=now_utc();
    from_tick((uint64_t)((int64_t)utc+local_offset(utc)),t);
    return 0;
}
static ABI int32_t rtc_current_clock(DateTime *t, int32_t minutes) {
    if (!t) return ERR_INVALID_POINTER;
    from_tick((uint64_t)((int64_t)now_utc()+(int64_t)minutes*60000000),t);
    return 0;
}
static ABI int32_t rtc_current_tick(uint64_t *tick) { if (!tick) return ERR_INVALID_POINTER; *tick=now_utc(); return 0; }
static ABI int32_t rtc_utc_to_local(const uint64_t *utc, uint64_t *local) {
    if (!utc || !local) return ERR_INVALID_POINTER;
    *local=(uint64_t)((int64_t)*utc+local_offset(*utc)); return 0;
}
static ABI int32_t rtc_local_to_utc(const uint64_t *local, uint64_t *utc) {
    if (!local || !utc) return ERR_INVALID_POINTER;
    *utc=(uint64_t)((int64_t)*local-local_offset(*local)); return 0;
}
static ABI int32_t rtc_day_of_week(int32_t year, int32_t month, int32_t day) {
    if (year<1 || year>9999) return ERR_INVALID_YEAR;
    if (month<1 || month>12) return ERR_INVALID_MONTH;
    if (day<1 || day>days_in_month(year,month)) return ERR_INVALID_DAY;
    return (int32_t)((days_from_civil(year,month,day)+1)%7); /* 0001-01-01 was a Monday */
}
static ABI int32_t rtc_get_tick(const DateTime *t, uint64_t *tick) {
    if (!t || !tick) return ERR_INVALID_POINTER;
    int32_t e=validate(t);
    if (e) return e;
    *tick=to_tick(t); return 0;
}
static ABI int32_t rtc_set_tick(DateTime *t, const uint64_t *tick) {
    if (!t || !tick) return ERR_INVALID_POINTER;
    from_tick(*tick,t); return 0;
}
static ABI uint32_t rtc_tick_resolution(void) { return 1000000; }
static ABI int32_t rtc_set_time_t(DateTime *t, int64_t seconds) {
    if (!t) return ERR_INVALID_POINTER;
    if (seconds<0) return (int32_t)0x80B50003; /* INVALID_VALUE */
    from_tick(UNIX_EPOCH_TICKS+(uint64_t)seconds*1000000u,t); return 0;
}
static ABI int32_t rtc_get_time_t(const DateTime *t, int64_t *seconds) {
    if (!t || !seconds) return ERR_INVALID_POINTER;
    int32_t e=validate(t);
    if (e) return e;
    uint64_t tick=to_tick(t);
    *seconds=tick<UNIX_EPOCH_TICKS ? 0 : (int64_t)((tick-UNIX_EPOCH_TICKS)/1000000); return 0;
}
/* "Wed, 25 Sep 2026 12:00:00 +0300" for the given UTC tick (NULL = now) in local time. */
static ABI int32_t rtc_rfc2822_local(char *out, const uint64_t *utc_tick) {
    if (!out) return ERR_INVALID_POINTER;
    uint64_t utc=utc_tick ? *utc_tick : now_utc();
    int64_t offset=local_offset(utc);
    DateTime t; from_tick((uint64_t)((int64_t)utc+offset),&t);
    static const char *days[]={"Sun","Mon","Tue","Wed","Thu","Fri","Sat"};
    static const char *months[]={"Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"};
    int64_t minutes=offset/60000000;
    char text[64];
    snprintf(text,sizeof(text),"%s, %02u %s %04u %02u:%02u:%02u %c%02d%02d",days[rtc_day_of_week(t.year,t.month,t.day)],t.day,
             months[t.month-1],t.year,t.hour,t.minute,t.second,minutes<0 ? '-' : '+',
             (int)((minutes<0 ? -minutes : minutes)/60),(int)((minutes<0 ? -minutes : minutes)%60));
    memcpy(out,text,strlen(text)+1); /* 31 characters + NUL, the SDK's buffer size */
    return 0;
}

/* Windows FILETIME: 100 ns units since 1601-01-01 UTC. */
#define WIN32_EPOCH_TICKS ((uint64_t)584388*TICKS_PER_DAY) /* days from 0001-01-01 to 1601-01-01 */
/* sceRtcGetWin32FileTime(const SceRtcDateTime *, uint64_t *) and sceRtcSetWin32FileTime(SceRtcDateTime *, uint64_t):
 * the date-time structure, not a tick (CUSA04909 asks for 1970-01-01 at 0xccb5d7). */
static ABI int32_t rtc_get_win32_filetime(const DateTime *t, uint64_t *filetime) {
    if (!t || !filetime) return ERR_INVALID_POINTER;
    int32_t e=validate(t);
    if (e) return e;
    const uint64_t tick=to_tick(t);
    if (tick<WIN32_EPOCH_TICKS) return (int32_t)0x80B50003; /* INVALID_VALUE */
    *filetime=(tick-WIN32_EPOCH_TICKS)*10; return 0;
}
static ABI int32_t rtc_set_win32_filetime(DateTime *t, uint64_t filetime) {
    if (!t) return ERR_INVALID_POINTER;
    from_tick(WIN32_EPOCH_TICKS+filetime/10,t); return 0;
}
/* Date parsing. RFC 3339 ("2026-11-20T12:34:56.789+09:00", "Z" for UTC), RFC 2822 ("Fri, 20 Nov 2026 12:34:56
 * +0900", "GMT"/"UT"/"Z" zones) and the plain "2026-11-20 12:34:56"; the result is the UTC tick. */
#define ERR_INVALID_FORMAT ((int32_t)0x80B50012)
static int digits(const char **p, int count, int *out) {
    int v=0;
    for (int i=0;i<count;++i) { if ((*p)[i]<'0' || (*p)[i]>'9') return 0; v=v*10+(*p)[i]-'0'; }
    *p+=count; *out=v; return 1;
}
static int zone(const char **p, int64_t *minutes) {
    const char *s=*p;
    if (*s=='Z' || *s=='z') { *p=s+1; *minutes=0; return 1; }
    if (!strncmp(s,"GMT",3) || !strncmp(s,"UTC",3)) { *p=s+3; *minutes=0; return 1; }
    if (!strncmp(s,"UT",2)) { *p=s+2; *minutes=0; return 1; }
    if (*s!='+' && *s!='-') return 0;
    int sign=*s=='-' ? -1 : 1, h, m;
    ++s;
    if (!digits(&s,2,&h)) return 0;
    if (*s==':') ++s;
    if (!digits(&s,2,&m)) return 0;
    *p=s; *minutes=sign*(h*60+m); return 1;
}
static int32_t finish(DateTime *t, int64_t zone_minutes, uint64_t *out) {
    int32_t e=validate(t);
    if (e) return e;
    *out=(uint64_t)((int64_t)to_tick(t)-zone_minutes*60000000); return 0;
}
static int32_t parse_iso(const char *s, uint64_t *out, int need_zone) {
    int y,mo,d,h,mi,se; DateTime t={0};
    if (!digits(&s,4,&y) || *s++!='-' || !digits(&s,2,&mo) || *s++!='-' || !digits(&s,2,&d)) return ERR_INVALID_FORMAT;
    if (*s!='T' && *s!='t' && *s!=' ') return ERR_INVALID_FORMAT;
    ++s;
    if (!digits(&s,2,&h) || *s++!=':' || !digits(&s,2,&mi) || *s++!=':' || !digits(&s,2,&se)) return ERR_INVALID_FORMAT;
    uint32_t us=0;
    if (*s=='.') {
        ++s; uint32_t scale=100000; int any=0;
        while (*s>='0' && *s<='9') { if (scale) { us+=(uint32_t)(*s-'0')*scale; scale/=10; } ++s; any=1; }
        if (!any) return ERR_INVALID_FORMAT;
    }
    int64_t minutes=0;
    if (*s) { if (!zone(&s,&minutes) || *s) return ERR_INVALID_FORMAT; }
    else if (need_zone) return ERR_INVALID_FORMAT;
    t.year=(uint16_t)y; t.month=(uint16_t)mo; t.day=(uint16_t)d; t.hour=(uint16_t)h; t.minute=(uint16_t)mi;
    t.second=(uint16_t)se; t.microsecond=us;
    return finish(&t,minutes,out);
}
static int32_t parse_rfc2822(const char *s, uint64_t *out) {
    static const char *months[]={"Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"};
    const char *comma=strchr(s,',');
    if (comma) s=comma+1;
    while (*s==' ') ++s;
    int d=0,y,h,mi,se=0,mo=-1;
    while (*s>='0' && *s<='9') d=d*10+*s++-'0';
    while (*s==' ') ++s;
    for (int i=0;i<12;++i) if (!strncmp(s,months[i],3)) mo=i+1;
    if (mo<0) return ERR_INVALID_FORMAT;
    s+=3; while (*s==' ') ++s;
    if (!digits(&s,4,&y) || *s++!=' ') return ERR_INVALID_FORMAT;
    if (!digits(&s,2,&h) || *s++!=':' || !digits(&s,2,&mi)) return ERR_INVALID_FORMAT;
    if (*s==':') { ++s; if (!digits(&s,2,&se)) return ERR_INVALID_FORMAT; }
    while (*s==' ') ++s;
    int64_t minutes=0;
    if (*s && !zone(&s,&minutes)) return ERR_INVALID_FORMAT;
    DateTime t={(uint16_t)y,(uint16_t)mo,(uint16_t)d,(uint16_t)h,(uint16_t)mi,(uint16_t)se,0};
    return finish(&t,minutes,out);
}
static ABI int32_t rtc_parse_rfc3339(uint64_t *tick, const char *text) {
    if (!tick || !text) return ERR_INVALID_POINTER;
    return parse_iso(text,tick,1);
}
static ABI int32_t rtc_parse_datetime(uint64_t *tick, const char *text) {
    if (!tick || !text) return ERR_INVALID_POINTER;
    while (*text==' ') ++text;
    return text[0]>='0' && text[0]<='9' && text[4]=='-' ? parse_iso(text,tick,0) : parse_rfc2822(text,tick);
}

static const RuntimeExport exports[]={
    {"sceRtcGetCurrentClockLocalTime",rtc_current_local}, {"sceRtcGetCurrentClock",rtc_current_clock},
    {"sceRtcGetCurrentTick",rtc_current_tick}, {"sceRtcGetCurrentNetworkTick",rtc_current_tick},
    {"sceRtcConvertUtcToLocalTime",rtc_utc_to_local}, {"sceRtcConvertLocalTimeToUtc",rtc_local_to_utc},
    {"sceRtcGetDayOfWeek",rtc_day_of_week}, {"sceRtcGetTick",rtc_get_tick}, {"sceRtcSetTick",rtc_set_tick},
    {"sceRtcGetTickResolution",rtc_tick_resolution}, {"sceRtcSetTime_t",rtc_set_time_t},
    {"sceRtcGetTime_t",rtc_get_time_t}, {"sceRtcFormatRFC2822LocalTime",rtc_rfc2822_local},
    {"sceRtcGetWin32FileTime",rtc_get_win32_filetime}, {"sceRtcSetWin32FileTime",rtc_set_win32_filetime},
    {"sceRtcParseRFC3339",rtc_parse_rfc3339}, {"sceRtcParseDateTime",rtc_parse_datetime},
};
uintptr_t runtime_rtc_resolve(const char *name) { return RUNTIME_LOOKUP(exports,name); }
