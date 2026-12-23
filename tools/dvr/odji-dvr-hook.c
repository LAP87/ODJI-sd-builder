// SPDX-License-Identifier: MIT
// Copyright (c) 2026 ODJI SD Builder contributors.
/*
 * odji-dvr-hook — generic LD_PRELOAD hook for dji_glasses stock DVR control.
 * Verified live on Goggles N3 (e3t_zv300, fw 01.00.0900 / build 29024);
 * the RecordManager symbols/offsets are also present in Goggles 3 (zv902).
 * This file is part of ODJI SD Builder (MIT); no DJI code is included.
 *
 * It uses the existing RecordManager singleton in libapp_util.so (same
 * symbols and field offsets on N3/G3/G2: handle +0x18, record id +0x2c) and the
 * exported media_recorder_get_param/set_param from libMediaRecorderClient.
 * On G2 (e3t_zv900, build 19109), media_rec_param is 336 bytes (path at +0x50
 * instead of +0x54) and libapp_util.so does not export getGogglesRecordID or
 * setGogglesRecordID. The hook reads the raw id field *(uint32_t*)(rm + 0x2c)
 * and refuses to start if it is non-zero (never silently start BackgroundRecord
 * id 1 on eMMC). G2 19109 exports both
 * GlassCoolie::handleRecordCaptureKeyEventEbh (the symbol interposed below)
 * and GlassCoolie::handleRecordEventEh (the inner handler), so the key
 * override symbol/ABI matches G2 statically; live physical-key validation
 * remains pending.
 * It does not create a second MediaRecorderClient, so it does not displace
 * RecordManager's "client_gui" listener in dji_media_server.
 *
 * Triggers (all optional, no effect until the main agent uses them):
 *  1. Command file (default /data/dji/odji_dvr.cmd, override with ODJI_DVR_CMD).
 *     The file must already exist and be writable/readable (create it once
 *     as su; dji_services can open/truncate existing system_data_file files
 *     but cannot create regular files there). Commands, one per line:
 *         start
 *         stop
 *         toggle
 *         status
 *         fps NUM DEN        (or NUM/DEN) set recorder frame rate id 0
 *         fps                print current recorder frame rate
 *     The hook truncates the file after reading it.
 *  2. Key override: while the flag file exists (default /data/dji/odji_dvr.key,
 *     override with ODJI_DVR_KEY_FLAG), a short press of the stock Rec&Cap
 *     button calls RecordManager::startRecord/stopRecord instead of the
 *     stock handler. Long press is left to the stock handler.
 *  3. Kill switch: /data/dji/odji_dvr.off or env ODJI_DVR_DISABLE.
 *  4. Status file: /data/dji/odji_dvr.status (override ODJI_DVR_STATUS)
 *     is overwritten after each command (it must already exist).
 *
 * Build (aarch64/bionic):
 *   aarch64-linux-android28-clang -O2 -Wall -Wextra -fPIC -fvisibility=hidden \
 *       -shared -o odji-dvr-hook.so odji-dvr-hook.c -ldl -llog
 * Host syntax check: cc -O2 -Wall -Wextra -fPIC -shared -DHOST_TEST ...
 *
 * Logs go to logcat tag "ODJIDVR" (__android_log_print); on host builds to
 * stderr.  Nothing here writes to /vendor or /system.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifdef __ANDROID__
#include <android/log.h>
#define LOG_TAG "ODJIDVR"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, LOG_TAG, __VA_ARGS__)
#else
#define LOGI(...) do { fprintf(stderr, "ODJIDVR I: "); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#define LOGW(...) do { fprintf(stderr, "ODJIDVR W: "); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#endif

#define DEFAULTS_DIR "/data/dji"
#define CMD_PATH_DEFAULT DEFAULTS_DIR "/odji_dvr.cmd"
#define KEY_FLAG_DEFAULT DEFAULTS_DIR "/odji_dvr.key"
#define OFF_FILE_DEFAULT DEFAULTS_DIR "/odji_dvr.off"
#define STATUS_PATH_DEFAULT DEFAULTS_DIR "/odji_dvr.status"

#define PARAM_SIZE 600
typedef struct {
    uint32_t mask, id;
    uint8_t pad0[0x28];          /* up to 0x30 */
    uint32_t fps_num, fps_den;   /* +0x30, +0x34 */
    uint8_t pad1[PARAM_SIZE - 0x38];
} rec_param_t;
_Static_assert(sizeof(rec_param_t) == PARAM_SIZE, "media_rec_param must be 600 bytes");

#define REC_PARAM_FPS 0x40u
#define REC_PARAM_PATH 0x10u
enum { RM_HANDLE = 0x18, RM_ID = 0x2c };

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

static size_t off_path(void) { return detect_g2_abi() ? 0x50 : 0x54; }

static struct {
    void *(*get_instance)(void);
    int (*start)(void *);
    int (*stop)(void *);
    int (*state)(void *);
    int (*init_state)(void *);
    uint32_t (*get_id)(void *);
    void (*set_id)(void *, uint32_t);
    void **instance;
    int (*get_param)(void *, void *);
    int (*set_param)(void *, void *);
} R;

static uint32_t read_record_id_raw(void *rm)
{
    return *(uint32_t *)((uint8_t *)rm + RM_ID);
}

static uint32_t read_record_id(void *rm)
{
    if (R.get_id) return R.get_id(rm);
    return read_record_id_raw(rm);
}

/* Never start BackgroundRecord/unknown id 1: on G2 the get/set symbols are
 * absent (raw id field is verified at +0x2c), so refuse if the id is non-zero
 * rather than mutating an unknown struct field or letting stock start id 1. */
static int ensure_normal_id(void *rm)
{
    uint32_t id = read_record_id(rm);
    if (id == 0) return 0;
    if (R.set_id) {
        R.set_id(rm, 0);
        uint32_t after = read_record_id(rm);
        if (after == 0) {
            LOGW("record id was %u, set to NormalRecord(0)", id);
            return 0;
        }
        LOGW("refusing start: record id still %u after set (need 0)", after);
        return -1;
    }
    LOGW("refusing start: record id is %u (need NormalRecord 0) and no setter is exported", id);
    return -1;
}

static void resolve(void)
{
    if (!R.get_instance) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11getInstanceEv");
        *(void **)&R.get_instance = p;
    }
    if (!R.start) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11startRecordEv");
        *(void **)&R.start = p;
    }
    if (!R.stop) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager10stopRecordEv");
        *(void **)&R.stop = p;
    }
    if (!R.state) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11getRecStateEv");
        *(void **)&R.state = p;
    }
    if (!R.init_state) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager12getInitStateEv");
        *(void **)&R.init_state = p;
    }
    if (!R.get_id) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager18getGogglesRecordIDEv");
        *(void **)&R.get_id = p;
    }
    if (!R.set_id) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager18setGogglesRecordIDE21media_rec_record_id_e");
        *(void **)&R.set_id = p;
    }
    if (!R.instance) {
        void *p = dlsym(RTLD_DEFAULT, "_ZN13RecordManager9mInstanceE");
        R.instance = (void **)p;
    }
    if (!R.get_param) {
        void *p = dlsym(RTLD_DEFAULT, "media_recorder_get_param");
        *(void **)&R.get_param = p;
    }
    if (!R.set_param) {
        void *p = dlsym(RTLD_DEFAULT, "media_recorder_set_param");
        *(void **)&R.set_param = p;
    }
}

static int is_ui_process(void)
{
    char cmd[256];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, cmd, sizeof cmd - 1);
    close(fd);
    if (n <= 0) return 0;
    cmd[n] = 0;
    const char *base = strrchr(cmd, '/');
    base = base ? base + 1 : cmd;
    return strcmp(base, "dji_glasses") == 0;
}

static const char *env_or(const char *name, const char *def)
{
    const char *v = getenv(name);
    return v && *v ? v : def;
}

static int kill_switch_active(void)
{
    if (getenv("ODJI_DVR_DISABLE") && *getenv("ODJI_DVR_DISABLE")) return 1;
    return access(env_or("ODJI_DVR_OFF_FILE", OFF_FILE_DEFAULT), F_OK) == 0;
}

static int parse_fps(const char *s, uint32_t *num, uint32_t *den)
{
    char *end = NULL;
    unsigned long a = strtoul(s, &end, 10);
    if (end == s || a == 0 || a > UINT32_MAX) return -1;
    if (*end == '/' || *end == ':') {
        const char *b = end + 1;
        char *end2 = NULL;
        unsigned long d = strtoul(b, &end2, 10);
        if (end2 == b || *end2 || d == 0 || d > UINT32_MAX) return -1;
        *num = (uint32_t)a; *den = (uint32_t)d;
    } else if (*end == 0) {
        *num = (uint32_t)a; *den = 1;
    } else {
        return -1;
    }
    return 0;
}

static int rate_get(void *rm, uint32_t *num, uint32_t *den)
{
    if (!rm || !R.get_param) return -1;
    void *handle = *(void **)((uint8_t *)rm + RM_HANDLE);
    if (!handle) return -1;
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = REC_PARAM_FPS;
    p.id = *(uint32_t *)((uint8_t *)rm + RM_ID);
    int r = R.get_param(handle, &p);
    if (r == 0) { *num = p.fps_num; *den = p.fps_den; }
    return r;
}

static int rate_set(void *rm, uint32_t num, uint32_t den)
{
    if (!rm || !R.set_param) return -1;
    void *handle = *(void **)((uint8_t *)rm + RM_HANDLE);
    if (!handle) return -1;
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = REC_PARAM_FPS;
    p.id = *(uint32_t *)((uint8_t *)rm + RM_ID);
    p.fps_num = num;
    p.fps_den = den;
    return R.set_param(handle, &p);
}

static void *current_manager(int need_ready)
{
    resolve();
    if (!R.get_instance || !R.start || !R.stop || !R.state) return NULL;
    if (!R.instance || !*R.instance) {
        if (!need_ready) return NULL;
        return NULL;
    }
    void *rm = *R.instance;
    if (!rm) return NULL;
    if (need_ready && R.init_state && !R.init_state(rm)) return NULL;
    if (need_ready && !*(void **)((uint8_t *)rm + RM_HANDLE)) return NULL;
    return rm;
}

/* 0 = ok / handled, -1 = not available (do not call start/stop), -2 = call failed */
static int record_toggle(void)
{
    void *rm = current_manager(1);
    if (!rm) return -1;
    int s = R.state(rm);
    if (s == 2 || s == 3) {
        int r = R.stop(rm);
        LOGI("toggle: stop (state=%d) -> %d", s, r);
        return r == 0 ? 0 : -2;
    }
    if (s == 4) {
        LOGI("toggle: stopping, ignored");
        return 0;
    }
    if (ensure_normal_id(rm) != 0) return -1;
    int r = R.start(rm);
    LOGI("toggle: start (state=%d) -> %d", s, r);
    return r == 0 ? 0 : -2;
}

static void write_status_file(const char *cmd)
{
    int init = -1, state = -1;
    uint32_t id = 0, fps_num = 0, fps_den = 0;
    char path[256] = "";
    void *rm = current_manager(0);
    if (rm) {
        if (R.init_state) init = R.init_state(rm);
        state = R.state(rm);
        id = read_record_id(rm);
        (void)rate_get(rm, &fps_num, &fps_den);
        void *handle = *(void **)((uint8_t *)rm + RM_HANDLE);
        if (handle && R.get_param) {
            rec_param_t p;
            memset(&p, 0, sizeof p);
            p.mask = REC_PARAM_PATH;
            p.id = id;
            if (R.get_param(handle, &p) == 0) {
                const char *s = (const char *)&p + off_path();
                snprintf(path, sizeof path, "%s", s);
            }
        }
    }
    char buf[640];
    int n = snprintf(buf, sizeof buf,
                     "cmd=%s\ninit=%d\nstate=%d\nid=%u\nfps=%u/%u\npath=%s\n",
                     cmd ? cmd : "", init, state, id, fps_num, fps_den, path);
    if (n <= 0) return;
    const char *p = env_or("ODJI_DVR_STATUS", STATUS_PATH_DEFAULT);
    int fd = open(p, O_WRONLY | O_TRUNC | O_CLOEXEC);
    if (fd < 0) return;
    if (n >= (int)sizeof buf) n = (int)sizeof buf - 1;
    ssize_t written = write(fd, buf, (size_t)n);
    (void)written;
    close(fd);
}

static void handle_command_inner(char *line)
{
    while (*line == ' ' || *line == '\t') line++;
    char *end = line + strlen(line);
    while (end > line && (end[-1] == '\n' || end[-1] == '\r' || end[-1] == ' ' || end[-1] == '\t')) *--end = 0;
    if (!*line || *line == '#') return;

    char *save = NULL;
    char *cmd = strtok_r(line, " \t", &save);
    if (!cmd) return;
    if (!strcmp(cmd, "start") || !strcmp(cmd, "stop") || !strcmp(cmd, "toggle") || !strcmp(cmd, "status") || !strcmp(cmd, "fps")) {
        /* ok */
    } else {
        LOGW("unknown command: %s", cmd);
        return;
    }

    if (!strcmp(cmd, "status")) {
        void *rm = current_manager(0);
        if (!rm) { LOGI("status: no RecordManager instance"); return; }
        int s = R.state(rm);
        void *handle = *(void **)((uint8_t *)rm + RM_HANDLE);
        uint32_t id = read_record_id(rm);
        int init = R.init_state ? R.init_state(rm) : -1;
        uint32_t n = 0, d = 0;
        int rr = rate_get(rm, &n, &d);
        LOGI("status: init=%d state=%d id=%u handle=%p fps=%u/%u (get=%d)",
             init, s, id, handle, n, d, rr);
        return;
    }
    if (!strcmp(cmd, "fps")) {
        void *rm = current_manager(0);
        if (!rm) { LOGI("fps: no RecordManager instance"); return; }
        char *a = strtok_r(NULL, " \t", &save);
        if (a) {
            uint32_t n = 0, d = 0;
            int ok;
            if (strchr(a, '/') || strchr(a, ':')) ok = parse_fps(a, &n, &d) == 0;
            else {
                char *b = strtok_r(NULL, " \t", &save);
                char *e1 = NULL, *e2 = NULL;
                unsigned long nn = strtoul(a, &e1, 10), dd = b ? strtoul(b, &e2, 10) : 0;
                ok = e1 && !*e1 && b && e2 && !*e2 && nn && dd && nn <= UINT32_MAX && dd <= UINT32_MAX;
                if (ok) { n = (uint32_t)nn; d = (uint32_t)dd; }
            }
            if (!ok) { LOGW("fps: bad argument"); return; }
            int r = rate_set(rm, n, d);
            LOGI("fps set %u/%u -> %d", n, d, r);
        } else {
            uint32_t n = 0, d = 0;
            int r = rate_get(rm, &n, &d);
            LOGI("fps get -> %d: %u/%u", r, n, d);
        }
        return;
    }

    void *rm = current_manager(1);
    if (!rm) {
        LOGW("%s: RecordManager not ready (no instance/init/handle)", cmd);
        return;
    }
    if (!strcmp(cmd, "toggle")) { record_toggle(); return; }
    if (!strcmp(cmd, "start")) {
        if (ensure_normal_id(rm) != 0) {
            LOGW("start: refused because record id is not NormalRecord(0)");
            return;
        }
        int was = R.state(rm);
        int r = R.start(rm);
        LOGI("start -> %d (was state %d)", r, was);
    } else if (!strcmp(cmd, "stop")) {
        int was = R.state(rm);
        int r = R.stop(rm);
        LOGI("stop -> %d (was state %d)", r, was);
    }
}

static void handle_command(char *line)
{
    char copy[256];
    snprintf(copy, sizeof copy, "%s", line);
    char *save = NULL;
    char *first = strtok_r(copy, " \t\r\n", &save);
    handle_command_inner(line);
    write_status_file(first ? first : "");
}

static void *worker(void *arg)
{
    (void)arg;
    const char *cmd_path = env_or("ODJI_DVR_CMD", CMD_PATH_DEFAULT);
    char last[256] = "";
    for (;;) {
        struct timespec ts = { .tv_sec = 0, .tv_nsec = 100000000L };
        nanosleep(&ts, NULL);
        if (kill_switch_active()) continue;
        int fd = open(cmd_path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        char buf[256];
        ssize_t n = read(fd, buf, sizeof buf - 1);
        close(fd);
        if (n <= 0) continue;
        buf[n] = 0;
        /* Truncate so the same command is not repeated. */
        int wfd = open(cmd_path, O_WRONLY | O_TRUNC | O_CLOEXEC);
        if (wfd >= 0) close(wfd);
        /* Ignore an unchanged stale line when truncating failed. */
        if (!strcmp(buf, last)) continue;
        snprintf(last, sizeof last, "%s", buf);
        LOGI("command: %s", buf);
        handle_command(buf);
    }
    return NULL;
}

__attribute__((constructor))
static void odji_dvr_hook_init(void)
{
    if (!is_ui_process()) return;
    if (kill_switch_active()) return;
    resolve();
    if (!R.get_instance) {
        LOGW("RecordManager::getInstance not resolved yet; worker will retry");
    } else {
        LOGI("loaded: RecordManager=%p start=%p stop=%p state=%p instance=%p get=%p set=%p",
             (void *)R.get_instance, (void *)R.start, (void *)R.stop, (void *)R.state,
             (void *)R.instance, (void *)R.get_param, (void *)R.set_param);
    }
    pthread_t th;
    if (pthread_create(&th, NULL, worker, NULL) == 0) pthread_detach(th);
    else LOGW("pthread_create failed");
}

/* Stock Rec&Cap key handler: short press toggles NormalRecord while key flag exists. */
__attribute__((visibility("default")))
void _ZN11GlassCoolie27handleRecordCaptureKeyEventEbh(void *self, _Bool long_press, unsigned char trigger)
{
    static void (*real)(void *, _Bool, unsigned char);
    if (!real) real = (void (*)(void *, _Bool, unsigned char))dlsym(RTLD_NEXT, "_ZN11GlassCoolie27handleRecordCaptureKeyEventEbh");
    if (is_ui_process() && !kill_switch_active() && !long_press &&
        access(env_or("ODJI_DVR_KEY_FLAG", KEY_FLAG_DEFAULT), F_OK) == 0) {
        if (record_toggle() >= 0) return;
    }
    if (real) real(self, long_press, trigger);
}
