// SPDX-License-Identifier: MIT
// Copyright (c) 2026 ODJI SD Builder contributors.
/*
 * odji-dvrctl — minimal stock NormalRecord controller for DJI goggles
 * (verified live on Goggles N3 e3t_zv300, fw 01.00.0900 / build 29024;
 *  Goggles 3 1600 binaries expose the same RecorderService C API).
 *
 * This file is part of ODJI SD Builder. It contains no DJI binaries or
 * decompiled code; it calls the user's stock system libraries at runtime.
 *
 * It speaks to dji_media_server's "RecorderService" through the stock
 * libMediaRecorderClient.so C API (the same API RecordManager and the stock
 * test_record_client use).  No RecordManager instance is needed and no DJI
 * process has to be modified.
 *
 * Build:
 *   tools/dvr/build.sh   (or aarch64-linux-android28-clang -O2 -Wall -Wextra -o odji-dvrctl odji-dvrctl.c -ldl)
 *
 * Run it from the dji_services domain (e.g. flat /vendor/odji-dvrctl via the
 * dji_blackbox 19/31 shell).  Running it as su:s0 usually fails at
 * servicemanager (no service_manager find for default_android_service).
 *
 * ABI facts verified in N3 0900 binaries (same C API exported by G3 1600):
 *  - media_recorder_create(void **handle, media_rec_client_cfg *cfg)
 *      cfg (+0 type=int 1, +8 time_cb, +16 status_cb, +24 error_cb,
 *           +32 server_died_cb, +40 context); 48 bytes.
 *  - media_recorder_start/stop(handle, record_id)  (record id is in x1)
 *  - media_rec_param: 600 bytes on N3/G3 (venc +0x50, path +0x54) and
 *    336 bytes on G2 19109 (venc +0x4c, path +0x50). All other fields match:
 *      +0x00 u32 mask, +0x04 s32 record id
 *      +0x08 s32 dev_index, +0x0c s32 file_type, +0x10 s32 status
 *      +0x18 u64 current_time, +0x20 u64 split_time
 *      +0x28 u32 width, +0x2c u32 height
 *      +0x30 u32 fps_num, +0x34 u32 fps_den
 *      +0x38 u32 bitrate, +0x3c u32 volume, +0x40 u32 max_duration
 *      +0x44 u32 video_channel, +0x48 u32 audio_channel
 *      +0x50 (+0x4c on G2) u32 venc_type, +0x54 (+0x50 on G2) char path[256]
 *  - masks: 0x1 state, 0x2 dev, 0x4 file type, 0x8 time, 0x10 path,
 *           0x20 resolution, 0x40 fps, 0x80 bitrate, 0x100 volume,
 *           0x200 max duration, 0x400 venc type, 0x800 video channel,
 *           0x1000 audio channel
 *  - record ids: 0 NormalRecord (SD DCIM/DJI_*.MP4), 1 BackgroundRecord
 *    (hardcoded /mnt/media_rw/emulated = eMMC), 2 3DVideoRecord (disabled),
 *    3 RecordStreamSink (shares NormalRecord graph, no file writer found).
 *  - status values: 0 loaded, 1 idle, 2 starting, 3 recording, 4 stopping.
 *
 * Note: libMediaRecorderClient registers its listener under the fixed client
 * name "client_gui", the same name RecordManager in dji_glasses uses.  A
 * short-lived helper replaces that listener while it lives; after it exits
 * the stock RecordManager no longer receives status callbacks until the UI is
 * restarted.  Use this while dji_glasses is stopped (e.g. a Raven/view session
 * owns the display), or use odji-dvr-hook.so inside dji_glasses.
 */
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;

#define PARAM_SIZE 600
typedef struct {
    u32 mask;
    s32 id;
    u8 body[PARAM_SIZE - 8];
} rec_param_t;
_Static_assert(sizeof(rec_param_t) == PARAM_SIZE, "media_rec_param must be 600 bytes");

#define M_STATE   0x0001u
#define M_DEV     0x0002u
#define M_FILETYPE 0x0004u
#define M_TIME    0x0008u
#define M_PATH    0x0010u
#define M_RES     0x0020u
#define M_FPS     0x0040u
#define M_BITRATE 0x0080u
#define M_VOLUME  0x0100u
#define M_MAXDUR  0x0200u
#define M_VENC    0x0400u
#define M_VCH     0x0800u
#define M_ACH     0x1000u

#define ID_NORMAL 0
#define ID_BG     1
#define ID_3D     2
#define ID_STREAM 3

typedef int (*fn_create_t)(void **handle, void *cfg);
typedef int (*fn_destroy_t)(void *handle);
typedef int (*fn_rec_t)(void *handle, int record_id);
typedef int (*fn_param_t)(void *handle, rec_param_t *param);

typedef struct {
    fn_create_t create;
    fn_destroy_t destroy;
    fn_rec_t start, stop;
    fn_param_t get, set;
} api_t;

static api_t A;
static void *g_lib;
static int g_is_g2_abi = -1;

static int detect_g2_abi(void)
{
    if (g_is_g2_abi >= 0) return g_is_g2_abi;
    const char *env = getenv("ODJI_DVR_ABI");
    if (env && *env) {
        if (!strcmp(env, "g2")) { g_is_g2_abi = 1; return 1; }
        if (!strcmp(env, "n3") || !strcmp(env, "g3")) { g_is_g2_abi = 0; return 0; }
    }
    FILE *f = fopen("/system/build.prop", "r");
    if (f) {
        char line[256];
        while (fgets(line, sizeof line, f)) {
            size_t len = strlen(line);
            while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r'))
                line[--len] = '\0';
            if (!strcmp(line, "ro.product.device=e3t_zv900")) {
                fclose(f);
                g_is_g2_abi = 1;
                return 1;
            }
        }
        fclose(f);
    }
    g_is_g2_abi = 0;
    return 0;
}

static size_t off_venc(void) { return detect_g2_abi() ? 0x4c : 0x50; }
static size_t off_path(void) { return detect_g2_abi() ? 0x50 : 0x54; }

/* Callback layout required by media_recorder_create (N3 0900 / G3 1600). */
typedef struct {
    s32 type;               /* +0: 1 = client_gui (same as RecordManager) */
    s32 pad;
    void *on_time;          /* +8  (void *ctx, int id, long long total, long long clip) */
    void *on_status;        /* +16 (void *ctx, int id, int status) */
    void *on_error;         /* +24 (void *ctx, int id, int error) */
    void *on_server_died;   /* +32 (void *ctx) */
    void *context;          /* +40 */
} client_cfg_t;
_Static_assert(sizeof(client_cfg_t) == 48, "media_rec_client_cfg must be 48 bytes");

static void cb_time(void *ctx, int id, long long total, long long clip)
{
    (void)ctx; (void)id; (void)total; (void)clip;
}
static void cb_status(void *ctx, int id, int status)
{
    (void)ctx; (void)id; (void)status;
}
static void cb_error(void *ctx, int id, int error)
{
    (void)ctx; (void)id; (void)error;
}
static void cb_died(void *ctx) { (void)ctx; }

static void put_u32(rec_param_t *p, size_t off, u32 v)
{
    memcpy((u8 *)p + off, &v, sizeof v);
}
static u32 get_u32(const rec_param_t *p, size_t off)
{
    u32 v = 0;
    memcpy(&v, (const u8 *)p + off, sizeof v);
    return v;
}
static u64 get_u64(const rec_param_t *p, size_t off)
{
    u64 v = 0;
    memcpy(&v, (const u8 *)p + off, sizeof v);
    return v;
}
static void put_str(rec_param_t *p, size_t off, size_t max, const char *s)
{
    size_t n = strlen(s);
    if (n >= max) n = max - 1;
    memcpy((u8 *)p + off, s, n);
    ((u8 *)p + off)[n] = 0;
}

static void msleep(unsigned ms)
{
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (long)(ms % 1000) * 1000000L;
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) { }
}

static void now_str(char *buf, size_t n)
{
    struct timespec ts;
    struct tm tm;
    clock_gettime(CLOCK_REALTIME, &ts);
    localtime_r(&ts.tv_sec, &tm);
    snprintf(buf, n, "%02d:%02d:%02d.%03ld",
             tm.tm_hour, tm.tm_min, tm.tm_sec, ts.tv_nsec / 1000000L);
}

static int load_api(const char *libname)
{
    memset(&A, 0, sizeof A);
    g_lib = dlopen(libname, RTLD_NOW | RTLD_LOCAL);
    if (!g_lib) {
        fprintf(stderr, "dlopen(%s): %s\n", libname, dlerror());
        return -1;
    }
#define LOAD(field, sym) do { \
        *(void **)(&A.field) = dlsym(g_lib, sym); \
        if (!A.field) { fprintf(stderr, "dlsym(%s): %s\n", sym, dlerror()); return -1; } \
    } while (0)
    LOAD(create, "media_recorder_create");
    LOAD(destroy, "media_recorder_destroy");
    LOAD(start, "media_recorder_start");
    LOAD(stop, "media_recorder_stop");
    LOAD(get, "media_recorder_get_param");
    LOAD(set, "media_recorder_set_param");
#undef LOAD
    return 0;
}

static int client_open(void **out)
{
    client_cfg_t cfg;
    memset(&cfg, 0, sizeof cfg);
    cfg.type = 1;               /* client_gui, same type RecordManager uses */
    cfg.on_time = cb_time;
    cfg.on_status = cb_status;
    cfg.on_error = cb_error;
    cfg.on_server_died = cb_died;
    cfg.context = NULL;
    void *h = NULL;
    int r = A.create(&h, &cfg);
    if (r != 0) {
        fprintf(stderr, "media_recorder_create failed: %d\n", r);
        return r;
    }
    if (!h) {
        fprintf(stderr, "media_recorder_create returned NULL handle\n");
        return -1;
    }
    *out = h;
    return 0;
}

static int get_state(void *h, int id, int *out)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = M_STATE;
    p.id = id;
    int r = A.get(h, &p);
    if (r != 0) return r;
    *out = (int)get_u32(&p, 0x10);
    return 0;
}

static int get_path(void *h, int id, char *out, size_t n)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = M_PATH;
    p.id = id;
    int r = A.get(h, &p);
    if (r != 0) return r;
    const char *s = (const char *)&p + off_path();
    size_t len = strnlen(s, 255);
    if (!n) return 0;
    if (len >= n) len = n - 1;
    memcpy(out, s, len);
    out[len] = 0;
    return 0;
}

static int get_fps(void *h, int id, u32 *num, u32 *den)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = M_FPS;
    p.id = id;
    int r = A.get(h, &p);
    if (r != 0) return r;
    *num = get_u32(&p, 0x30);
    *den = get_u32(&p, 0x34);
    return 0;
}

static int set_fps(void *h, int id, u32 num, u32 den)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = M_FPS;
    p.id = id;
    put_u32(&p, 0x30, num);
    put_u32(&p, 0x34, den);
    return A.set(h, &p);
}

static int set_path(void *h, int id, const char *path)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = M_PATH;
    p.id = id;
    put_str(&p, off_path(), 256, path);
    return A.set(h, &p);
}

static int parse_fps(const char *s, u32 *num, u32 *den)
{
    char *end = NULL;
    unsigned long a = strtoul(s, &end, 10);
    if (end == s || a == 0 || a > UINT32_MAX) return -1;
    if (*end == '/' || *end == ':') {
        const char *b = end + 1;
        char *end2 = NULL;
        unsigned long d = strtoul(b, &end2, 10);
        if (end2 == b || *end2 || d == 0 || d > UINT32_MAX) return -1;
        *num = (u32)a; *den = (u32)d;
    } else if (*end == 0) {
        *num = (u32)a; *den = 1;
    } else {
        return -1;
    }
    return 0;
}

static const char *state_name(int s)
{
    switch (s) {
    case 0: return "loaded";
    case 1: return "idle";
    case 2: return "starting";
    case 3: return "recording";
    case 4: return "stopping";
    default: return "unknown";
    }
}

static int print_status(void *h, int id, int all)
{
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = all ? (M_STATE | M_DEV | M_FILETYPE | M_PATH | M_RES | M_FPS |
                    M_BITRATE | M_VOLUME | M_MAXDUR | M_VENC | M_VCH | M_ACH)
                 : (M_STATE | M_DEV | M_FILETYPE | M_PATH | M_RES | M_FPS);
    p.id = id;
    int r = A.get(h, &p);
    if (r != 0) {
        fprintf(stderr, "get_param(id=%d, mask=0x%x) failed: %d\n", id, p.mask, r);
        return r;
    }
    int st = (int)get_u32(&p, 0x10);
    const char *path = (const char *)&p + off_path();
    printf("id=%d state=%d(%s) dev=%d file_type=%d res=%ux%u fps=%u/%u path=%s\n",
           id, st, state_name(st),
           (int)get_u32(&p, 0x08), (int)get_u32(&p, 0x0c),
           get_u32(&p, 0x28), get_u32(&p, 0x2c),
           get_u32(&p, 0x30), get_u32(&p, 0x34), path);
    if (all) {
        printf("  bitrate=%u volume=%u max_duration=%u venc_type=%u video_ch=%u audio_ch=%u\n",
               get_u32(&p, 0x38), get_u32(&p, 0x3c), get_u32(&p, 0x40),
               get_u32(&p, off_venc()), get_u32(&p, 0x44), get_u32(&p, 0x48));
        printf("  time=%llu split=%llu\n",
               (unsigned long long)get_u64(&p, 0x18),
               (unsigned long long)get_u64(&p, 0x20));
    }
    return 0;
}

static int wait_state(void *h, int id, int want, unsigned timeout_ms)
{
    unsigned waited = 0;
    int last = -1;
    while (waited <= timeout_ms) {
        int st = -1;
        int r = get_state(h, id, &st);
        if (r != 0) return r;
        last = st;
        if (st == want) return 0;
        msleep(100);
        waited += 100;
    }
    fprintf(stderr, "timeout waiting for id=%d state=%d(%s), last=%d(%s)\n",
            id, want, state_name(want), last, state_name(last));
    return -2;
}

static void log_ts(const char *fmt, ...)
{
    char ts[32];
    va_list ap;
    now_str(ts, sizeof ts);
    printf("[%s] ", ts);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

static int do_start(void *h, int id, const char *fps, const char *path, unsigned wait_ms)
{
    if (fps) {
        u32 n, d;
        if (parse_fps(fps, &n, &d) != 0) {
            fprintf(stderr, "bad fps '%s' (want NUM/DEN)\n", fps);
            return -1;
        }
        int r = set_fps(h, id, n, d);
        log_ts("set_fps id=%d %u/%u -> %d", id, n, d, r);
        if (r != 0) return r;
    }
    if (path) {
        int r = set_path(h, id, path);
        log_ts("set_path id=%d '%s' -> %d", id, path, r);
        if (r != 0) return r;
    }
    char before[512] = "";
    (void)get_path(h, id, before, sizeof before);
    int r = A.start(h, id);
    log_ts("media_recorder_start(id=%d) -> %d", id, r);
    if (r != 0) {
        fprintf(stderr, "start failed: %d\n", r);
        return r;
    }
    r = wait_state(h, id, 3, wait_ms);
    if (r != 0) {
        fprintf(stderr, "start did not reach recording: %d\n", r);
        return r;
    }
    char after[512] = "";
    (void)get_path(h, id, after, sizeof after);
    log_ts("recording id=%d path=%s", id, after[0] ? after : "(unknown)");
    if (before[0] && after[0] && strcmp(before, after) == 0)
        log_ts("note: path unchanged from prior value '%s'", before);
    return 0;
}

static int do_stop(void *h, int id, unsigned wait_ms)
{
    char path[512] = "";
    (void)get_path(h, id, path, sizeof path);
    int r = A.stop(h, id);
    log_ts("media_recorder_stop(id=%d) -> %d", id, r);
    if (r == -1005) {       /* -0x3ed: already stopped / not recording */
        int st = -1;
        if (get_state(h, id, &st) == 0 && st == 1) {
            log_ts("already idle id=%d", id);
            return 0;
        }
    }
    if (r != 0) {
        fprintf(stderr, "stop failed: %d\n", r);
        return r;
    }
    r = wait_state(h, id, 1, wait_ms);
    if (r != 0) {
        fprintf(stderr, "stop did not reach idle: %d\n", r);
        return r;
    }
    char after[512] = "";
    (void)get_path(h, id, after, sizeof after);
    log_ts("idle id=%d final_path=%s", id, after[0] ? after : path);
    return 0;
}

static void usage(void)
{
    fprintf(stderr,
        "usage: odji-dvrctl [--lib PATH] [--id N] [--wait-ms MS] <command> [args]\n"
        "  status                 read NormalRecord state/path/fps (id 0 unless --id)\n"
        "  info                   status plus bitrate/volume/channel/time fields\n"
        "  start [--fps N/D] [--path P]\n"
        "  stop\n"
        "  record --seconds S [--fps N/D] [--path P]\n"
        "  fps [N/D]              read or set recorder frame rate\n"
        "options:\n"
        "  --id N      record id: 0 NormalRecord (default), 1 BackgroundRecord\n"
        "              (eMMC!), 3 RecordStreamSink\n"
        "  --seconds S seconds to record with 'record' (fractional allowed)\n"
        "  --fps N/D   frame rate, e.g. 60000/1001 (NTSC) or 50/1 (PAL)\n"
        "  --path P    external mRecPath (debug only; bypasses DCF names)\n"
        "  --wait-ms M state-change timeout in ms (default 5000 start, 15000 stop)\n"
        "  --lib PATH  alternate libMediaRecorderClient.so path\n"
        "  -h, --help\n");
}

int main(int argc, char **argv)
{
    const char *lib = "libMediaRecorderClient.so";
    const char *cmd = NULL;
    const char *fps = NULL, *path = NULL;
    int id = 0;
    int have_id = 0;
    long wait_start = 5000, wait_stop = 15000;
    double seconds = -1;
    int info = 0;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strcmp(a, "-h") || !strcmp(a, "--help")) { usage(); return 0; }
        else if (!strcmp(a, "--lib") && i + 1 < argc) lib = argv[++i];
        else if (!strcmp(a, "--id") && i + 1 < argc) { id = atoi(argv[++i]); have_id = 1; }
        else if (!strcmp(a, "--fps") && i + 1 < argc) fps = argv[++i];
        else if (!strcmp(a, "--path") && i + 1 < argc) path = argv[++i];
        else if (!strcmp(a, "--wait-ms") && i + 1 < argc) {
            long v = atol(argv[++i]);
            if (v > 0) { wait_start = wait_stop = v; }
        } else if (!strcmp(a, "--seconds") && i + 1 < argc) {
            seconds = atof(argv[++i]);
        } else if (!strcmp(a, "-s") && i + 1 < argc) {
            seconds = atof(argv[++i]);
        } else if (!strcmp(a, "--info")) {
            info = 1;
        } else if (a[0] == '-' && a[1]) {
            fprintf(stderr, "unknown option: %s\n", a); usage(); return 2;
        } else if (!cmd) {
            cmd = a;
        } else if (!strcmp(cmd, "record") && seconds < 0) {
            seconds = atof(a);
        } else if (!strcmp(cmd, "fps") && !fps) {
            fps = a;
        } else {
            fprintf(stderr, "unexpected argument: %s\n", a); usage(); return 2;
        }
    }
    if (!cmd) { usage(); return 2; }
    if (!strcmp(cmd, "info")) { info = 1; cmd = "status"; }

    if (id == ID_BG && (!strcmp(cmd, "start") || !strcmp(cmd, "record")))
        fprintf(stderr, "WARNING: id=1 BackgroundRecord writes to /mnt/media_rw/emulated (eMMC), not SD\n");
    if (id == ID_3D)
        fprintf(stderr, "WARNING: id=2 3DVideoRecord is disabled in recorder_cfg.json (not created)\n");

    if (load_api(lib) != 0) return 1;
    void *h = NULL;
    int rc = 1;
    if (client_open(&h) != 0) goto out;
    {
        int probe_state = -1;
        int pr = get_state(h, id, &probe_state);
        if (pr == -1004) {
            fprintf(stderr,
                    "RecorderService unavailable (ret %d): the client cannot reach the "
                    "binder service; run inside dji_services (root ADB su lacks permission "
                    "on Enforcing builds)\n", pr);
            fflush(NULL);
            _exit(1);
        }
    }

    if (!strcmp(cmd, "status")) {
        (void)have_id;
        rc = print_status(h, id, info) == 0 ? 0 : 1;
    } else if (!strcmp(cmd, "fps")) {
        if (fps) {
            u32 n, d;
            if (parse_fps(fps, &n, &d) != 0) {
                fprintf(stderr, "bad fps '%s'\n", fps); goto out;
            }
            int r = set_fps(h, id, n, d);
            log_ts("set_fps id=%d %u/%u -> %d", id, n, d, r);
            if (r != 0) goto out;
        }
        u32 n = 0, d = 0;
        int r = get_fps(h, id, &n, &d);
        if (r != 0) { fprintf(stderr, "get_fps failed: %d\n", r); goto out; }
        printf("fps=%u/%u\n", n, d);
        rc = 0;
    } else if (!strcmp(cmd, "start")) {
        rc = do_start(h, id, fps, path, (unsigned)wait_start) == 0 ? 0 : 1;
    } else if (!strcmp(cmd, "stop")) {
        rc = do_stop(h, id, (unsigned)wait_stop) == 0 ? 0 : 1;
    } else if (!strcmp(cmd, "record")) {
        if (seconds < 0) { fprintf(stderr, "record needs --seconds S\n"); goto out; }
        if (do_start(h, id, fps, path, (unsigned)wait_start) != 0) goto out;
        unsigned remaining = (unsigned)(seconds * 1000.0);
        int saw_rec = 1, early = 0;
        while (remaining > 0) {
            unsigned step = remaining > 100 ? 100 : remaining;
            msleep(step);
            remaining -= step;
            int st = -1;
            if (get_state(h, id, &st) == 0 && st == 1) { early = 1; break; }
        }
        if (early) log_ts("recording ended early (id=%d state=idle)", id);
        else log_ts("record timer elapsed (%.3fs)", seconds);
        (void)saw_rec;
        if (do_stop(h, id, (unsigned)wait_stop) != 0) goto out;
        rc = 0;
    } else {
        fprintf(stderr, "unknown command: %s\n", cmd); usage(); rc = 2;
    }

out:
    if (h) {
        int r = A.destroy(h);
        if (r != 0) log_ts("media_recorder_destroy -> %d", r);
    }
    if (g_lib) dlclose(g_lib);
    return rc;
}
