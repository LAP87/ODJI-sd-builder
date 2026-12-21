/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 ODJI SD Builder contributors.
 *
 * Stock-menu ODJI OS selector preload for the N3 SD-card OS.
 *
 * Loaded into the stock /system/bin/dji_glasses UI service by sdsvc.x only
 * (N3_ODJI_MENU=1). It adds a single "ODJI" row to the stock main sidebar;
 * selecting it swaps the list to the ODJI OS page (Back, Stock, and one row
 * per loadable OS entry under /data/n3/os.d/<id>.sh). Selecting an entry
 * atomically writes /data/n3/custom_os.selection and reboots;
 * /data/n3/custom_os_handoff.sh dispatches the selected entry on the next
 * boot. Custom OSes are separate UIs and never get the ODJI menu; their own
 * "return to stock" hook only has to write "stock" to the selection file and
 * reboot.
 *
 * Injection shape (N3 fw 01.00.0900 / build 29024):
 *   - patch object-vtable slots Reload (55) and Dismiss (57) of the stock
 *     main menu pointed to by the libew_gls.so GOT slot +0x6316bf0;
 *   - inside Reload run the stock Reload against a zero-count view of the
 *     menu data source, then add the ODJI rows and stock rows explicitly
 *     with MxBindableAbstractMenu_AddItemFromData (fresh EwNewStringAnsi
 *     strings and cloned row templates, cleared enable outlets).
 * Any missing symbol, unsupported build or failed mprotect leaves the stock
 * UI untouched.
 *
 * Freestanding on purpose: only dlsym/dlopen are imported from bionic; all
 * file, directory, sleep and memory calls are raw syscalls. The late init
 * thread is started through a dlsym-resolved pthread_create pointer so the
 * preload does not pull bionic pthread/stdio machinery at load time.
 */
#include <stddef.h>
#include <stdint.h>

#ifndef N3_ODJI_BUILD
#define N3_ODJI_BUILD "@BUILD@"
#endif

#define ENV_MARKER "N3_ODJI_MENU=1"
#define DATA_DIR "/data/n3"
#define SELECT_PATH DATA_DIR "/custom_os.selection"
#define OS_DIR DATA_DIR "/os.d"
#define LOG_PATH DATA_DIR "/odji_menu.log"
#define OFF_PATH DATA_DIR "/odji_menu.off"
#define BEEPS_OFF_PATH DATA_DIR "/beeps.off"
#define BUILD_PROP "/system/build.prop"
#define COMM_PATH "/proc/self/comm"
#define ENVIRON_PATH "/proc/self/environ"

#define MAX_ENTRIES 8
#define MAX_ROWS (2 + MAX_ENTRIES)
#define MAX_MENUS 2
#define MAX_ID 40
#define MAX_LABEL 40
#define MAX_TITLE 64
#define MAX_SUB 16
#define MAX_PATH 160

#define DS_OFFSET (73 * 8)
#define SLOT_RELOAD 55
#define SLOT_DISMISS 57
#define SLOT_POST 60
#define DS_SIZE 11
#define DS_AT 12
#define GOT_MAIN 0x6316bf0UL

#define AT_FDCWD (-100L)
#define O_RDONLY 0L
#define O_WRONLY 1L
#define O_CREAT 0100L
#define O_TRUNC 01000L
#define O_APPEND 02000L
#define O_CLOEXEC 02000000L
/* AArch64 kernel/ABI values (musl bits/fcntl.h), not the x86 asm-generic ones. */
#define O_DIRECTORY 040000L
#define O_NOFOLLOW 0100000L
#define PROT_READ 1
#define PROT_WRITE 2
#define DT_DIR 4
#define DT_LNK 10

#define RTLD_NOW 2
#define RTLD_NOLOAD 4
#define RTLD_DEFAULT_HANDLE ((void *)0)
#define RTLD_NEXT_HANDLE ((void *)-1L)

#define NR_openat 56L
#define NR_close 57L
#define NR_getdents64 61L
#define NR_read 63L
#define NR_write 64L
#define NR_fsync 82L
#define NR_nanosleep 101L
#define NR_reboot 142L
#define NR_geteuid 175L
#define NR_mprotect 226L
#define NR_renameat 38L

extern void *dlsym(void *, const char *);
extern void *dlopen(const char *, int);

/* ---- logging / small freestanding helpers ------------------------------ */

static int s_len(const char *s)
{
    int n = 0;
    while (s && s[n])
        n++;
    return n;
}

static int s_eq(const char *a, const char *b)
{
    while (*a && *b) {
        if (*a != *b)
            return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static void s_copy(char *dst, size_t cap, const char *src)
{
    size_t i = 0;
    if (!cap)
        return;
    while (src && src[i] && i + 1 < cap) {
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
}

static int s_starts(const char *s, const char *prefix)
{
    while (*prefix) {
        if (*s != *prefix)
            return 0;
        s++;
        prefix++;
    }
    return 1;
}

static int s_ends(const char *s, const char *suffix)
{
    int n = s_len(s), m = s_len(suffix);
    if (m > n)
        return 0;
    return s_eq(s + n - m, suffix);
}

static int s_contains(const char *hay, const char *needle)
{
    int i, j;
    for (i = 0; hay[i]; i++) {
        for (j = 0; needle[j] && hay[i + j] == needle[j]; j++)
            ;
        if (!needle[j])
            return 1;
    }
    return 0;
}

static void m_zero(void *dst, long n)
{
    char *d = (char *)dst;
    while (n-- > 0)
        *d++ = 0;
}

static void m_copy(void *dst, const void *src, long n)
{
    char *d = (char *)dst;
    const char *s = (const char *)src;
    while (n-- > 0)
        *d++ = *s++;
}

/* ---- syscall layer ------------------------------------------------------ */

#if defined(__aarch64__)
static inline long sc0(long nr)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0");
    __asm__ volatile("svc #0" : "=r"(x0) : "r"(x8) : "memory", "cc");
    return x0;
}

static inline long sc1(long nr, long a0)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8) : "memory", "cc");
    return x0;
}

static inline long sc2(long nr, long a0, long a1)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1) : "memory", "cc");
    return x0;
}

static inline long sc3(long nr, long a0, long a1, long a2)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory", "cc");
    return x0;
}

static inline long sc4(long nr, long a0, long a1, long a2, long a3)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    register long x3 __asm__("x3") = a3;
    __asm__ volatile("svc #0" : "+r"(x0)
                     : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory", "cc");
    return x0;
}

static long sys_openat(long dirfd, const char *path, long flags, long mode)
{
    return sc4(NR_openat, dirfd, (long)path, flags, mode);
}

static long sys_read(long fd, void *buf, long n)
{
    return sc3(NR_read, fd, (long)buf, n);
}

static long sys_write(long fd, const void *buf, long n)
{
    return sc3(NR_write, fd, (long)buf, n);
}

static long sys_close(long fd)
{
    return sc1(NR_close, fd);
}

static long sys_getdents64(long fd, void *buf, long n)
{
    return sc3(NR_getdents64, fd, (long)buf, n);
}

static long sys_fsync(long fd)
{
    return sc1(NR_fsync, fd);
}

static long sys_mprotect(void *addr, long len, long prot)
{
    return sc3(NR_mprotect, (long)addr, len, prot);
}

static long sys_geteuid(void)
{
    return sc0(NR_geteuid);
}

static long sys_reboot(void)
{
    return sc4(NR_reboot, 0xfee1deadL, 672274793L, 0x01234567L, 0);
}

static long sys_renameat(long olddirfd, const char *oldpath,
                         long newdirfd, const char *newpath)
{
    return sc4(NR_renameat, olddirfd, (long)oldpath, newdirfd, (long)newpath);
}

static void sys_sleep_ms(int ms)
{
    long ts[2];
    ts[0] = ms / 1000;
    ts[1] = (ms % 1000) * 1000000L;
    sc2(NR_nanosleep, (long)ts, 0);
}
#elif defined(N3_ODJI_MENU_TEST)
#define TEST_UNUSED __attribute__((unused))
static TEST_UNUSED long sys_openat(long d, const char *p, long f, long m)
{
    (void)d; (void)p; (void)f; (void)m;
    return -1;
}
static TEST_UNUSED long sys_read(long f, void *b, long n) { (void)f; (void)b; (void)n; return -1; }
static TEST_UNUSED long sys_write(long f, const void *b, long n) { (void)f; (void)b; (void)n; return -1; }
static TEST_UNUSED long sys_close(long f) { (void)f; return -1; }
static TEST_UNUSED long sys_getdents64(long f, void *b, long n) { (void)f; (void)b; (void)n; return -1; }
static TEST_UNUSED long sys_fsync(long f) { (void)f; return -1; }
static TEST_UNUSED long sys_mprotect(void *a, long l, long p) { (void)a; (void)l; (void)p; return -1; }
static TEST_UNUSED long sys_geteuid(void) { return -1; }
static TEST_UNUSED long sys_reboot(void) { return -1; }
static TEST_UNUSED long sys_renameat(long od, const char *op, long nd, const char *np)
{
    (void)od; (void)op; (void)nd; (void)np;
    return -1;
}
static TEST_UNUSED void sys_sleep_ms(int ms) { (void)ms; }
#else
#error "n3_odji_menu.c needs AArch64"
#endif

static void log_line(const char *msg)
{
    long fd = sys_openat(AT_FDCWD, LOG_PATH, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0)
        return;
    sys_write(fd, "[odji-menu] ", 12);
    sys_write(fd, msg, s_len(msg));
    sys_write(fd, "\n", 1);
    sys_fsync(fd);
    sys_close(fd);
}

static void log_value(const char *prefix, int value)
{
    char buf[64];
    char digits[16];
    int i = 0, d = 0;
    while (prefix[i] && i < 48) {
        buf[i] = prefix[i];
        i++;
    }
    if (value < 0 && i < 63) {
        buf[i++] = '-';
        value = -value;
    }
    if (value == 0)
        digits[d++] = '0';
    while (value > 0 && d < 15) {
        digits[d++] = (char)('0' + value % 10);
        value /= 10;
    }
    while (d > 0 && i < 63)
        buf[i++] = digits[--d];
    buf[i] = '\0';
    log_line(buf);
}

static long read_file(const char *path, char *buf, long cap)
{
    long fd, n = 0;
    if (cap <= 0)
        return -1;
    fd = sys_openat(AT_FDCWD, path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW, 0);
    if (fd < 0)
        return -1;
    while (n < cap - 1) {
        long got = sys_read(fd, buf + n, cap - 1 - n);
        if (got <= 0)
            break;
        n += got;
    }
    sys_close(fd);
    buf[n] = '\0';
    return n;
}

static int file_exists(const char *path)
{
    long fd = sys_openat(AT_FDCWD, path, O_RDONLY | O_CLOEXEC, 0);
    if (fd < 0)
        return 0;
    sys_close(fd);
    return 1;
}

/* ---- optional PWM buzzer mute (touch /data/n3/beeps.off) ---------------- */

typedef int (*buzzer_play_fn)(unsigned, const char *, int, unsigned);
typedef int (*buzzer_stop_fn)(void);
typedef long (*buzzer_sink_fn)(void *, unsigned long, unsigned long, unsigned long);

static buzzer_play_fn g_real_buzzer_play;
static buzzer_stop_fn g_real_buzzer_stop;
static buzzer_sink_fn g_real_playback;
static buzzer_sink_fn g_real_play_note;
static buzzer_sink_fn g_real_warning;
static buzzer_sink_fn g_real_bat_warning;
static buzzer_sink_fn g_real_pairing;
static buzzer_sink_fn g_real_pairing_done;
static buzzer_sink_fn g_real_enable_bat;
static int g_beeps_logged;

static int beeps_muted(void)
{
    if (!file_exists(BEEPS_OFF_PATH))
        return 0;
    if (!g_beeps_logged) {
        g_beeps_logged = 1;
        log_line("beeps off");
    }
    return 1;
}

__attribute__((visibility("default")))
int buzzer_play(unsigned type, const char *name, int loop, unsigned vol)
{
    if (beeps_muted())
        return 1;
    if (!g_real_buzzer_play)
        g_real_buzzer_play = (buzzer_play_fn)dlsym(RTLD_NEXT_HANDLE, "buzzer_play");
    return g_real_buzzer_play ? g_real_buzzer_play(type, name, loop, vol) : 0;
}

__attribute__((visibility("default")))
int buzzer_stop(void)
{
    if (beeps_muted())
        return 0;
    if (!g_real_buzzer_stop)
        g_real_buzzer_stop = (buzzer_stop_fn)dlsym(RTLD_NEXT_HANDLE, "buzzer_stop");
    return g_real_buzzer_stop ? g_real_buzzer_stop() : 0;
}

__attribute__((visibility("default")))
long gs_buzzer_playback(void *ctx, unsigned long freq, unsigned long duty,
                        unsigned long ms)
{
    if (beeps_muted())
        return 0;
    if (!g_real_playback)
        g_real_playback = (buzzer_sink_fn)dlsym(RTLD_NEXT_HANDLE, "gs_buzzer_playback");
    return g_real_playback ? g_real_playback(ctx, freq, duty, ms) : 0;
}

__attribute__((visibility("default")))
long gs_buzzer_play_note(void *ctx, unsigned long note, unsigned long extra,
                         unsigned long unused)
{
    if (beeps_muted())
        return 0;
    if (!g_real_play_note)
        g_real_play_note = (buzzer_sink_fn)dlsym(RTLD_NEXT_HANDLE, "gs_buzzer_play_note");
    return g_real_play_note ? g_real_play_note(ctx, note, extra, unused) : 0;
}

#define BEEP_SYSTEM_FN(name, slot)                                            \
    __attribute__((visibility("default")))                                    \
    long name(void *a, unsigned long b, unsigned long c, unsigned long d)     \
    {                                                                         \
        if (beeps_muted())                                                    \
            return 0;                                                         \
        if (!(slot))                                                          \
            (slot) = (buzzer_sink_fn)dlsym(RTLD_NEXT_HANDLE, #name);          \
        return (slot) ? (slot)(a, b, c, d) : 0;                               \
    }

BEEP_SYSTEM_FN(gs_buzzer_warning, g_real_warning)
BEEP_SYSTEM_FN(gs_buzzer_BatWarning, g_real_bat_warning)
BEEP_SYSTEM_FN(gs_buzzer_pairing, g_real_pairing)
BEEP_SYSTEM_FN(gs_buzzer_pairing_done, g_real_pairing_done)

/* Battery-warning enable is state, not sound: always forward. */
__attribute__((visibility("default")))
long gs_buzzer_enable_bat(void *a, unsigned long b, unsigned long c,
                          unsigned long d)
{
    if (!g_real_enable_bat)
        g_real_enable_bat = (buzzer_sink_fn)dlsym(RTLD_NEXT_HANDLE, "gs_buzzer_enable_bat");
    return g_real_enable_bat ? g_real_enable_bat(a, b, c, d) : 0;
}

/* ---- activation gate ---------------------------------------------------- */

static int has_env_marker(void)
{
    static char env[8192];
    long n = read_file(ENVIRON_PATH, env, sizeof env);
    char *p;
    if (n <= 0)
        return 0;
    p = env;
    while (p < env + n) {
        char *end = p;
        while (end < env + n && *end)
            end++;
        *end = '\0';
        if (s_eq(p, ENV_MARKER))
            return 1;
        p = end + 1;
    }
    return 0;
}

static int comm_is_ui(void)
{
    char comm[64];
    if (read_file(COMM_PATH, comm, sizeof comm) <= 0)
        return 0;
    return s_contains(comm, "dji_glasses");
}

static int supported_build(void)
{
    char prop[8192];
    if (read_file(BUILD_PROP, prop, sizeof prop) <= 0)
        return 0;
    return s_contains(prop, "ro.build.version.incremental=" N3_ODJI_BUILD);
}

/* ---- entry discovery and selection ------------------------------------- */

typedef struct {
    char id[MAX_ID + 1];
    char label[MAX_LABEL + 1];
} entry_t;

static entry_t g_entries[MAX_ENTRIES];
static int g_nentries;
static char g_selection[MAX_ID + 1];
static int g_scan_ready;
static int g_selection_ready;

static int valid_id(const char *s)
{
    int i = 0, prev_dot = 0;
    if (!s || !s[0] || s[0] == '.')
        return 0;
    if (s_eq(s, "stock") || s_eq(s, "none"))
        return 0;
    while (s[i]) {
        char c = s[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-'))
            return 0;
        if (c == '.' && prev_dot)
            return 0;
        prev_dot = c == '.';
        if (i >= MAX_ID)
            return 0;
        i++;
    }
    return i > 0;
}

static int valid_label(const char *s)
{
    int i = 0;
    while (s && s[i]) {
        unsigned char c = (unsigned char)s[i];
        if (c < 0x20 || c > 0x7e)
            return 0;
        if (i >= MAX_LABEL)
            return 0;
        i++;
    }
    return i > 0;
}

/* Parse one directory entry: <id>.sh plus an optional "# name: <label>" line. */
int n3_odji_parse_entry(const char *filename, const char *first_line,
                        char *id_out, int id_cap, char *label_out, int label_cap)
{
    char stem[MAX_ID + 1];
    int n = s_len(filename), i, len;
    const char *p, *start, *end;
    if (n < 4 || !s_ends(filename, ".sh"))
        return 0;
    len = n - 3;
    if (len <= 0 || len > MAX_ID)
        return 0;
    for (i = 0; i < len; i++)
        stem[i] = filename[i];
    stem[len] = '\0';
    if (!valid_id(stem))
        return 0;
    s_copy(id_out, (size_t)id_cap, stem);

    s_copy(label_out, (size_t)label_cap, stem);
    if (!first_line || !s_starts(first_line, "# name:"))
        return 1;
    p = first_line + 7;
    while (*p == ' ' || *p == '\t')
        p++;
    start = p;
    end = p + s_len(p);
    while (end > start && (end[-1] == ' ' || end[-1] == '\t' ||
                           end[-1] == '\r' || end[-1] == '\n'))
        end--;
    len = (int)(end - start);
    if (len <= 0 || len > MAX_LABEL)
        return 1;
    for (i = 0; i < len; i++)
        label_out[i] = start[i];
    label_out[len] = '\0';
    if (!valid_label(label_out))
        s_copy(label_out, (size_t)label_cap, stem);
    return 1;
}

static int compare_labels(const char *a, const char *b)
{
    int k = 0;
    while (a[k] && b[k] && a[k] == b[k])
        k++;
    return (unsigned char)a[k] - (unsigned char)b[k];
}

static void insert_entry_sorted(const entry_t *e)
{
    int i;
    for (i = 0; i < g_nentries; i++)
        if (s_eq(g_entries[i].id, e->id))
            return;
    if (g_nentries >= MAX_ENTRIES)
        return;
    i = g_nentries;
    while (i > 0 && compare_labels(g_entries[i - 1].label, e->label) > 0) {
        g_entries[i] = g_entries[i - 1];
        i--;
    }
    g_entries[i] = *e;
    g_nentries++;
}

static void scan_entries(void)
{
    long fd;
    static char dbuf[4096];
    long n;
    if (g_scan_ready)
        return;
    g_scan_ready = 1;
    g_nentries = 0;
    fd = sys_openat(AT_FDCWD, OS_DIR, O_RDONLY | O_DIRECTORY | O_CLOEXEC, 0);
    if (fd < 0)
        return;
    for (;;) {
        long pos = 0;
        n = sys_getdents64(fd, dbuf, sizeof dbuf);
        if (n <= 0)
            break;
        while (pos + 19 <= n) {
            unsigned short reclen;
            unsigned char dtype;
            const char *name;
            unsigned long ino;
            long off;
            char path[MAX_PATH], line[160];
            entry_t e;
            m_copy(&ino, dbuf + pos, 8);
            m_copy(&off, dbuf + pos + 8, 8);
            m_copy(&reclen, dbuf + pos + 16, 2);
            m_copy(&dtype, dbuf + pos + 18, 1);
            (void)ino;
            (void)off;
            if (reclen < 20 || pos + (long)reclen > n)
                break;
            name = dbuf + pos + 19;
            pos += reclen;
            if (dtype == DT_DIR || dtype == DT_LNK)
                continue;
            if (!s_ends(name, ".sh") || name[0] == '.')
                continue;
            s_copy(path, sizeof path, OS_DIR "/");
            /* s_copy stops at cap; append the name only if it fits. */
            {
                int plen = s_len(path), k = 0;
                if (plen + s_len(name) + 1 >= (int)sizeof path)
                    continue;
                while (name[k] && plen + k + 1 < (int)sizeof path) {
                    path[plen + k] = name[k];
                    k++;
                }
                path[plen + k] = '\0';
            }
            line[0] = '\0';
            if (read_file(path, line, sizeof line) > 0) {
                int k = 0;
                while (line[k] && line[k] != '\n' && line[k] != '\r')
                    k++;
                line[k] = '\0';
            }
            if (n3_odji_parse_entry(name, line, e.id, sizeof e.id, e.label, sizeof e.label))
                insert_entry_sorted(&e);
        }
    }
    sys_close(fd);
}

static void read_selection(void)
{
    char buf[128];
    long n;
    int i = 0;
    if (g_selection_ready)
        return;
    g_selection_ready = 1;
    g_selection[0] = '\0';
    n = read_file(SELECT_PATH, buf, sizeof buf);
    if (n <= 0)
        return;
    while (buf[i] && buf[i] != '\n' && buf[i] != '\r' && buf[i] != ' ' && buf[i] != '\t')
        i++;
    buf[i] = '\0';
    if (s_eq(buf, "stock") || s_eq(buf, "none") || !buf[0])
        return;
    if (valid_id(buf))
        s_copy(g_selection, sizeof g_selection, buf);
}

static int selection_matches(const char *id)
{
    if (s_eq(id, "stock"))
        return !g_selection[0];
    return g_selection[0] && s_eq(g_selection, id);
}

#ifdef N3_ODJI_MENU_TEST
static char g_test_selected[MAX_ID + 1];
static int g_test_reboots;
#endif

static int write_selection(const char *id)
{
#ifdef N3_ODJI_MENU_TEST
    s_copy(g_test_selected, sizeof g_test_selected, id);
    return 1;
#else
    char tmp[MAX_PATH];
    const char *nl = "\n";
    long fd, rc;
    s_copy(tmp, sizeof tmp, SELECT_PATH ".tmp");
    fd = sys_openat(AT_FDCWD, tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0)
        return 0;
    rc = sys_write(fd, id, s_len(id));
    if (rc >= 0)
        rc = sys_write(fd, nl, 1);
    sys_fsync(fd);
    sys_close(fd);
    if (rc < 0)
        return 0;
    if (sys_renameat(AT_FDCWD, tmp, AT_FDCWD, SELECT_PATH) != 0)
        return 0;
    /* Make the rename survive the immediate reboot that follows. */
    {
        long dfd = sys_openat(AT_FDCWD, DATA_DIR,
                              O_RDONLY | O_DIRECTORY | O_CLOEXEC, 0);
        if (dfd < 0)
            return 0;
        rc = sys_fsync(dfd);
        sys_close(dfd);
        if (rc < 0)
            return 0;
    }
    return 1;
#endif
}

static void do_reboot(void)
{
#ifdef N3_ODJI_MENU_TEST
    g_test_reboots++;
#else
    sys_reboot();
#endif
}

/* ---- stock EW menu injection ------------------------------------------- */

typedef void (*fn_voidp)(void *);
typedef void *(*fn_newstr)(const char *);
typedef int (*fn_size)(void *);
typedef void *(*fn_at)(void *, int);
typedef int (*fn_setnoi)(void *, int);
typedef void (*fn_additem)(void *, void *);
typedef int (*fn_postsignal)(void *, void *, void *);
typedef int (*fn_pcreate)(unsigned long *, const void *, void *(*)(void *), void *);
typedef int (*fn_dladdr)(const void *, void *);

static fn_voidp g_orig_reload;
static fn_voidp g_orig_dismiss;
static fn_newstr g_new_str;
static fn_setnoi g_set_noi;
static fn_additem g_add_item;
static fn_postsignal g_post_signal;
static fn_dladdr g_dladdr;
static void *g_ew_base;
static void *g_main_vmt;
static int g_patched_main;

typedef struct {
    void *self;
    void *ds;
    int page;                    /* 0 = normal stock menu, 1 = ODJI OS list */
    int rows;
    unsigned long orig_size;
    unsigned long orig_at;
    char ids[MAX_ROWS][MAX_ID + 1];
    char labels[MAX_ROWS][MAX_LABEL + 1];
    unsigned char items[MAX_ROWS][256] __attribute__((aligned(8)));
    unsigned char acts[MAX_ROWS][64] __attribute__((aligned(8)));
    unsigned long markers[MAX_ROWS][4];
    int logged_reload;
    int logged_ok;
    int logged_fail;
} menu_state_t;

static menu_state_t g_menus[2];
static void *g_fake_ds_vmt[64];

static menu_state_t *state_for_self(void *self, int create)
{
    int i;
    for (i = 0; i < 2; i++)
        if (g_menus[i].self == self)
            return &g_menus[i];
    if (!create)
        return NULL;
    for (i = 0; i < 2; i++) {
        if (!g_menus[i].self) {
            m_zero(&g_menus[i], sizeof g_menus[i]);
            g_menus[i].self = self;
            return &g_menus[i];
        }
    }
    return NULL;
}

static int zero_count(void *ds)
{
    (void)ds;
    return 0;
}

static void menu_action(void *obj);

static int build_row(menu_state_t *ms, int row, const char *id,
                     const char *title_text, const char *sub_text,
                     const void *tmpl)
{
    const unsigned long *tp = (const unsigned long *)tmpl;
    unsigned long *act, *item;
    void *title, *sub;
    if (row < 0 || row >= MAX_ROWS || !tmpl || !g_new_str)
        return 0;
    /* Create the strings in this Reload frame and hand them straight to
     * AddItemFromData; EW's GC owns unshared strings, so never cache them
     * and never leave one unrooted across another allocation. */
    if (!title_text || !title_text[0] || !sub_text || !sub_text[0])
        return 0;
    title = g_new_str(title_text);
    if (!title)
        return 0;
    sub = g_new_str(sub_text);
    if (!sub)
        return 0;
    act = (unsigned long *)ms->acts[row];
    item = (unsigned long *)ms->items[row];
    m_zero(ms->acts[row], sizeof ms->acts[row]);
    if (tp[4])
        m_copy(ms->acts[row], (const void *)tp[4], sizeof ms->acts[row]);
    act[4] = (unsigned long)&ms->markers[row][0];
    act[5] = (unsigned long)menu_action;
    act[6] = (unsigned long)sub;
    m_zero(ms->items[row], sizeof ms->items[row]);
    m_copy(ms->items[row], tmpl, sizeof ms->items[row]);
    item[4] = (unsigned long)ms->acts[row];
    /* Keep no icon pointer: extra items sharing the template bitmap or a
     * hand-built ResourcesBitmap corrupt EW's GC reclaim walk. */
    item[5] = 0;
    item[10] = item[11] = item[12] = 0; /* no enable outlet */
    item[16] = (unsigned long)title;
    item[17] = (unsigned long)sub;
    ms->markers[row][0] = (unsigned long)row;
    ms->markers[row][1] = 1; /* EW GC skips non-heap slot objects whose +8 is nonzero */
    ms->markers[row][2] = 1;
    ms->markers[row][3] = 1;
    s_copy(ms->ids[row], sizeof ms->ids[row], id);
    s_copy(ms->labels[row], sizeof ms->labels[row], title_text);
    return 1;
}

static int inject_menu(menu_state_t *ms, void *self)
{
    void *ds, *now, *tmpl;
    void **real;
    int cnt, rows = 0, i;
    ms->rows = 0;
    if (!g_orig_reload || !g_new_str || !g_add_item || !ms || !self)
        return 0;
    ds = *(void **)((char *)self + DS_OFFSET);
    if (!ds)
        return 0;
    real = *(void ***)ds;
    if (!real || !real[DS_SIZE] || !real[DS_AT])
        return 0;
    ms->ds = ds;
    ms->orig_size = (unsigned long)real[DS_SIZE];
    ms->orig_at = (unsigned long)real[DS_AT];

    /* Run the stock Reload on a zero-count view: it clears the list and adds
     * nothing. We then add our rows and (on the main page) the stock rows
     * explicitly, with fresh strings and cleared enable outlets. */
    m_copy(g_fake_ds_vmt, real, sizeof g_fake_ds_vmt);
    g_fake_ds_vmt[DS_SIZE] = (void *)zero_count;
    *(void ***)ds = g_fake_ds_vmt;
    g_orig_reload(self);
    *(void ***)ds = real;

    now = *(void **)((char *)self + DS_OFFSET);
    if (!now)
        return 1;
    ds = now;
    real = *(void ***)ds;
    if (!real || !real[DS_SIZE] || !real[DS_AT])
        return 1;
    ms->ds = ds;
    ms->orig_size = (unsigned long)real[DS_SIZE];
    ms->orig_at = (unsigned long)real[DS_AT];
    cnt = ((fn_size)ms->orig_size)(ds);
    if (cnt < 1)
        return 1;
    tmpl = ((fn_at)ms->orig_at)(ds, 0);
    if (!tmpl)
        return 1;
    if (ms->page == 0) {
        if (build_row(ms, rows, "odji", "ODJI", "OS menu", tmpl)) {
            g_add_item(self, ms->items[rows]);
            rows++;
        }
    } else {
        if (build_row(ms, rows, "__back", "Back", "Main menu", tmpl)) {
            g_add_item(self, ms->items[rows]);
            rows++;
        }
        g_scan_ready = 0;
        g_selection_ready = 0;
        scan_entries();
        read_selection();
        if (build_row(ms, rows, "stock", "Stock",
                      selection_matches("stock") ? "Current" : "Select OS", tmpl)) {
            g_add_item(self, ms->items[rows]);
            rows++;
        }
        for (i = 0; i < g_nentries && rows < MAX_ROWS; i++) {
            if (build_row(ms, rows, g_entries[i].id, g_entries[i].label,
                          selection_matches(g_entries[i].id) ? "Current" : "Select OS", tmpl)) {
                g_add_item(self, ms->items[rows]);
                rows++;
            }
        }
    }
    if (!rows) {
        if (!ms->logged_fail) {
            log_line("prepare failed");
            ms->logged_fail = 1;
        }
    } else if (!ms->logged_ok) {
        log_value("menu rows=", rows);
        ms->logged_ok = 1;
    }
    ms->rows = rows;
    if (ms->page == 0) {
        for (i = 0; i < cnt; i++) {
            void *it = ((fn_at)ms->orig_at)(ds, i);
            if (it)
                g_add_item(self, it);
        }
    }
    if (g_set_noi)
        g_set_noi(self, 0);
    {
        void **v = *(void ***)self;
        if (v && v[SLOT_POST])
            ((fn_voidp)v[SLOT_POST])(self);
    }
    return 1;
}

static void hook_reload(void *self)
{
    menu_state_t *ms = state_for_self(self, 1);
    if (!ms) {
        if (g_orig_reload)
            g_orig_reload(self);
        return;
    }
    if (!ms->logged_reload) {
        log_line("reload hook");
        ms->logged_reload = 1;
    }
    if (!inject_menu(ms, self) && g_orig_reload)
        g_orig_reload(self);
}

static void hook_dismiss(void *self)
{
    menu_state_t *ms = state_for_self(self, 0);
    if (ms && ms->page == 1)
        ms->page = 0;
    if (g_orig_dismiss)
        g_orig_dismiss(self);
}

static void deferred_switch(void *slot_obj, void *arg)
{
    menu_state_t *ms = (menu_state_t *)slot_obj;
    int page = (int)(unsigned long)arg;
    if (!ms || !ms->self)
        return;
    ms->page = page;
    log_line(page ? "page selector" : "page main");
    if (!inject_menu(ms, ms->self) && g_orig_reload)
        g_orig_reload(ms->self);
}

static void schedule_page(menu_state_t *ms, int page)
{
    if (!g_post_signal) {
        log_line("defer unavailable");
        return;
    }
    /* Never rebuild the list inside an item's activation callback: the stock
     * Reload destroys the item whose callback is still on the stack. */
    g_post_signal(ms, (void *)deferred_switch, (void *)(unsigned long)page);
}

static void menu_action(void *obj)
{
    int mi, row, i;
    menu_state_t *found = NULL;
    int found_row = -1;
    char id[MAX_ID + 1];
    for (mi = 0; mi < 2 && !found; mi++) {
        menu_state_t *ms = &g_menus[mi];
        if (!ms->self || !ms->rows)
            continue;
        for (i = 0; i < ms->rows; i++) {
            if (obj == (void *)&ms->markers[i][0]) {
                found = ms;
                found_row = i;
                break;
            }
        }
    }
    if (!found || found_row < 0 || found_row >= found->rows)
        return;
    row = found_row;
    if (!found->ids[row][0])
        return;
    s_copy(id, sizeof id, found->ids[row]);
    log_line("action");
    if (s_eq(id, "odji")) {
        schedule_page(found, 1);
        return;
    }
    if (s_eq(id, "__back")) {
        schedule_page(found, 0);
        return;
    }
    if (write_selection(id)) {
        if (s_eq(id, "stock")) {
            log_line("selected stock");
            schedule_page(found, 0);
        } else {
            log_line("selected custom OS; rebooting");
            do_reboot();
        }
    } else {
        log_line("selection write failed");
    }
}

static int patch_slot(void **v, int slot, void *new_fn, void **out_orig)
{
    void *cur;
    unsigned long page;
    if (!v)
        return 0;
    cur = v[slot];
    if (!cur)
        return 0;
    if (cur == new_fn)
        return 1;
    *out_orig = cur;
    page = ((unsigned long)&v[slot]) & ~4095UL;
    if (sys_mprotect((void *)page, 8192, PROT_READ | PROT_WRITE) < 0)
        return 0;
    v[slot] = new_fn;
    sys_mprotect((void *)page, 8192, PROT_READ);
    return 1;
}

static int patch_menu(void *vmt, int *patched)
{
    void **v;
    int r, d;
    if (!vmt || *patched)
        return *patched;
    v = (void **)vmt;
    if (!v[SLOT_RELOAD])
        return 0;
    r = patch_slot(v, SLOT_RELOAD, (void *)hook_reload, (void **)&g_orig_reload);
    d = patch_slot(v, SLOT_DISMISS, (void *)hook_dismiss, (void **)&g_orig_dismiss);
    if (r && d) {
        *patched = 1;
        return 1;
    }
    return 0;
}

static void *lookup_handle(const char *path, const char *name)
{
    void *h = dlopen(path, RTLD_NOW | RTLD_NOLOAD);
    if (!h)
        return NULL;
    return dlsym(h, name);
}

static void *lookup_symbol_any(const char *name)
{
    static const char *const libs[] = {
        "/system/lib64/libew_gls.so",
        "/system/lib64/libewrte_gfx_soft.11.00.so",
        "/system/lib64/libewplatform_unity.so",
        "libew_gls.so",
        "libewrte_gfx_soft.11.00.so",
        "libewplatform_unity.so",
    };
    int i;
    void *p = dlsym(RTLD_DEFAULT_HANDLE, name);
    if (p)
        return p;
    for (i = 0; i < (int)(sizeof libs / sizeof libs[0]); i++) {
        p = lookup_handle(libs[i], name);
        if (p)
            return p;
    }
    return NULL;
}

static int resolve_ew(void)
{
    void *reload;
    void *info[4];
    if (!g_dladdr)
        return 0;
    g_new_str = (fn_newstr)lookup_symbol_any("EwNewStringAnsi");
    g_set_noi = (fn_setnoi)lookup_symbol_any("CoreVerticalList_OnSetNoOfItems");
    g_add_item = (fn_additem)lookup_symbol_any("MxBindableAbstractMenu_AddItemFromData");
    g_post_signal = (fn_postsignal)lookup_symbol_any("EwPostSignal");
    reload = lookup_symbol_any("MxBindableAbstractMenu_Reload");
    if (!g_new_str || !g_set_noi || !g_add_item || !g_post_signal || !reload)
        return 0;
    info[0] = info[1] = info[2] = info[3] = NULL;
    if (g_dladdr(reload, info) == 0 || !info[1])
        return 0;
    g_ew_base = info[1];
    return 1;
}

static void refresh_vmts(void)
{
    if (!g_ew_base)
        return;
    if (!g_main_vmt)
        g_main_vmt = *(void **)((char *)g_ew_base + GOT_MAIN);
}

static void *late_thread(void *arg)
{
    int i;
    (void)arg;
    for (i = 0; i < 160; i++) {
        sys_sleep_ms(250);
        if (!g_ew_base || !g_new_str || !g_set_noi || !g_add_item || !g_post_signal) {
            if (!resolve_ew())
                continue;
        }
        refresh_vmts();
        if (g_main_vmt && ((void **)g_main_vmt)[SLOT_RELOAD])
            patch_menu(g_main_vmt, &g_patched_main);
        if (g_patched_main) {
            log_line("stock menu patched");
            return NULL;
        }
    }
    log_line("stock menu patch timeout");
    return NULL;
}

__attribute__((constructor))
static void n3_odji_menu_init(void)
{
    fn_pcreate pc;
    unsigned long tid = 0;
    if (!has_env_marker())
        return;
    if (sys_geteuid() != 0)
        return;
    if (!comm_is_ui())
        return;
    if (file_exists(OFF_PATH))
        return;
    if (!supported_build())
        return;
    g_dladdr = (fn_dladdr)dlsym(RTLD_DEFAULT_HANDLE, "dladdr");
    pc = (fn_pcreate)dlsym(RTLD_DEFAULT_HANDLE, "pthread_create");
    if (!g_dladdr || !pc) {
        log_line("missing libc symbols");
        return;
    }
    if (pc(&tid, NULL, late_thread, NULL) != 0) {
        log_line("pthread_create failed");
        return;
    }
    log_line("late thread started");
}

/* ---- host unit-test hooks ---------------------------------------------- */

#ifdef N3_ODJI_MENU_TEST
void n3_odji_test_reset(void)
{
    m_zero(g_menus, sizeof g_menus);
    m_zero(g_entries, sizeof g_entries);
    g_nentries = 0;
    g_scan_ready = 1;
    g_selection_ready = 1;
    g_selection[0] = '\0';
    g_test_selected[0] = '\0';
    g_test_reboots = 0;
    g_new_str = NULL;
    g_set_noi = NULL;
    g_post_signal = NULL;
    g_orig_reload = NULL;
    g_orig_dismiss = NULL;
    g_menus[0].self = (void *)1;
}

void n3_odji_test_set_entries(const char *const *ids, const char *const *labels, int n)
{
    int i;
    g_nentries = 0;
    if (n > MAX_ENTRIES)
        n = MAX_ENTRIES;
    for (i = 0; i < n; i++) {
        s_copy(g_entries[i].id, sizeof g_entries[i].id, ids[i]);
        s_copy(g_entries[i].label, sizeof g_entries[i].label, labels[i]);
    }
    g_nentries = n;
}

void n3_odji_test_set_selection(const char *s)
{
    s_copy(g_selection, sizeof g_selection, s ? s : "");
    g_selection_ready = 1;
    g_scan_ready = 1;
}

void n3_odji_test_set_newstr(void *f)
{
    g_new_str = (fn_newstr)f;
}

int n3_odji_test_build_row(int menu_idx, int row, const char *id,
                           const char *title, const char *sub, const void *tmpl)
{
    if (menu_idx < 0 || menu_idx >= 2)
        return 0;
    return build_row(&g_menus[menu_idx], row, id, title, sub, tmpl);
}

const char *n3_odji_test_row_id(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= 2 || row < 0 || row >= MAX_ROWS)
        return NULL;
    return g_menus[menu_idx].ids[row];
}

void *n3_odji_test_item(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= 2 || row < 0 || row >= MAX_ROWS)
        return NULL;
    return g_menus[menu_idx].items[row];
}

int n3_odji_test_action(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= 2 || row < 0 || row >= MAX_ROWS)
        return 0;
    g_menus[menu_idx].rows = row + 1;
    menu_action((void *)&g_menus[menu_idx].markers[row][0]);
    return 1;
}

const char *n3_odji_test_selected(void) { return g_test_selected; }
int n3_odji_test_reboots(void) { return g_test_reboots; }
#endif
