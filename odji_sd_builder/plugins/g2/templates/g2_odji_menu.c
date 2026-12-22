/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 ODJI SD Builder contributors.
 *
 * Stock-menu ODJI OS selector preload for the Goggles 2 (e3t_zv900) SD-card OS.
 *
 * Loaded into the stock /system/bin/dji_glasses UI service only
 * (G2_ODJI_MENU=1). It adds one row per loadable OS entry under
 * /data/g2/os.d/<id>.sh, plus a "Stock" row, to the stock main and More menus.
 * Selecting an entry atomically writes /data/g2/custom_os.selection and
 * reboots; /data/g2/custom_os_handoff.sh dispatches the selected entry on the
 * next boot. Custom OSes are separate UIs and never load this preload; returning
 * to stock only requires writing "stock" to the selection file and rebooting.
 *
 * Injection shape (G2 fw 01.12.0000 / 10.00.81.84 / build 19109):
 *   - GOT object-vtable slots in libew_gls.so: +0x4283108 (main) and
 *     +0x4285388 (more);
 *   - MxBindableAbstractMenu vtable slots: Reload (52), Dismiss (54),
 *     Postreload (57);
 *   - data source pointer at menu + 72*8 (0x240), wrapped with private Size
 *     (11) and At (12) slots that prepend the ODJI rows;
 *   - G2 uses CoreOutline (+0xaa0) rather than CoreVerticalList, so this
 *     preload does NOT call CoreVerticalList_OnSetNoOfItems and relies on
 *     MxBindableAbstractMenu_Reload tail-calling Postreload itself.
 *   - EwNewStringAnsi is defined in libewrte_gfx_soft.11.00.so (imported by
 *     libew_gls.so); both are checked during late resolution.
 *
 * Freestanding AArch64: only dlsym/dlopen are imported; file, directory,
 * stat, sleep and memory calls are raw syscalls.
 */
#include <stddef.h>
#include <stdint.h>

#ifndef G2_ODJI_BUILD
#define G2_ODJI_BUILD "@BUILD@"
#endif

#define ENV_MARKER "G2_ODJI_MENU=1"
#define EXPECTED_DEVICE "e3t_zv900"
#define DATA_DIR "/data/g2"
#define SELECT_PATH DATA_DIR "/custom_os.selection"
#define OS_DIR DATA_DIR "/os.d"
#define LOG_PATH DATA_DIR "/odji_menu.log"
#define OFF_PATH DATA_DIR "/odji_menu.off"
#define BUILD_PROP "/system/build.prop"
#define COMM_PATH "/proc/self/comm"
#define ENVIRON_PATH "/proc/self/environ"

#define MAX_ENTRIES 8
#define MAX_ROWS (1 + MAX_ENTRIES)
#define MAX_MENUS 2
#define MAX_ID 40
#define MAX_LABEL 40
#define MAX_TITLE 64
#define MAX_SUB 16
#define MAX_PATH 160
#define MAX_ENVIRON 16384

#define DS_OFFSET (72 * 8)
#define SLOT_RELOAD 52
#define SLOT_DISMISS 54
#define SLOT_POST 57
#define DS_SIZE 11
#define DS_AT 12
#define GOT_MAIN 0x4283108UL
#define GOT_MORE 0x4285388UL

#define AT_FDCWD (-100L)
#define O_RDONLY 0L
#define O_WRONLY 1L
#define O_CREAT 0100L
#define O_TRUNC 01000L
#define O_APPEND 02000L
#define O_CLOEXEC 02000000L
#define O_DIRECTORY 0200000L
#define O_NOFOLLOW 0100000L
#define S_IFMT 0170000U
#define S_IFREG 0100000U
#define PROT_READ 1
#define PROT_WRITE 2
#define DT_DIR 4
#define DT_LNK 10

#define RTLD_NOW 2
#define RTLD_NOLOAD 4
#define RTLD_DEFAULT_HANDLE ((void *)0)

#define NR_renameat 38L
#define NR_openat 56L
#define NR_close 57L
#define NR_getdents64 61L
#define NR_read 63L
#define NR_write 64L
#define NR_fstat 80L
#define NR_fsync 82L
#define NR_nanosleep 101L
#define NR_reboot 142L
#define NR_geteuid 175L
#define NR_mprotect 226L

extern void *dlsym(void *, const char *);
extern void *dlopen(const char *, int);

struct kstat {
    uint64_t st_dev;
    uint64_t st_ino;
    uint32_t st_mode;
    uint32_t st_nlink;
    uint32_t st_uid;
    uint32_t st_gid;
    uint64_t st_rdev;
    uint64_t __pad1;
    int64_t st_size;
    int32_t st_blksize;
    int32_t __pad2;
    int64_t st_blocks;
    int64_t st_atime_sec;
    int64_t st_atime_nsec;
    int64_t st_mtime_sec;
    int64_t st_mtime_nsec;
    int64_t st_ctime_sec;
    int64_t st_ctime_nsec;
    uint32_t __unused[2];
};

/* ---- freestanding helpers ---------------------------------------------- */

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

static int prop_has_line(const char *buf, const char *key, const char *val)
{
    const char *p = buf;
    int klen = s_len(key);
    int vlen = s_len(val);
    while (*p) {
        const char *end = p;
        while (*end && *end != '\n' && *end != '\r')
            end++;
        if ((int)(end - p) == klen + 1 + vlen && s_starts(p, key) && p[klen] == '=') {
            int ok = 1, i;
            for (i = 0; i < vlen; i++) {
                if (p[klen + 1 + i] != val[i]) {
                    ok = 0;
                    break;
                }
            }
            if (ok)
                return 1;
        }
        p = end;
        while (*p == '\n' || *p == '\r')
            p++;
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

static long sys_fstat(long fd, struct kstat *st)
{
    return sc2(NR_fstat, fd, (long)st);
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
#elif defined(G2_ODJI_MENU_TEST)
#define TEST_UNUSED __attribute__((unused))
static TEST_UNUSED long sys_openat(long d, const char *p, long f, long m)
{
    (void)d; (void)p; (void)f; (void)m;
    return -1;
}
static TEST_UNUSED long sys_read(long f, void *b, long n) { (void)f; (void)b; (void)n; return -1; }
static TEST_UNUSED long sys_write(long f, const void *b, long n) { (void)f; (void)b; (void)n; return -1; }
static TEST_UNUSED long sys_close(long f) { (void)f; return -1; }
static TEST_UNUSED long sys_fstat(long f, struct kstat *st) { (void)f; (void)st; return -1; }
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
#error "g2_odji_menu.c needs AArch64"
#endif

static void log_line(const char *msg)
{
    long fd = sys_openat(AT_FDCWD, LOG_PATH, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0)
        return;
    sys_write(fd, "[g2-odji-menu] ", 15);
    sys_write(fd, msg, s_len(msg));
    sys_write(fd, "\n", 1);
    sys_close(fd);
}

static long read_proc_file(const char *path, char *buf, long cap)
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

static long read_regular_file(const char *path, char *buf, long cap)
{
    struct kstat st;
    long fd, n = 0;
    if (cap <= 0)
        return -1;
    fd = sys_openat(AT_FDCWD, path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW, 0);
    if (fd < 0)
        return -1;
    if (sys_fstat(fd, &st) < 0 || (st.st_mode & S_IFMT) != S_IFREG) {
        sys_close(fd);
        return -1;
    }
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

/* ---- activation gate ---------------------------------------------------- */

static int has_env_marker(void)
{
    static char env[MAX_ENVIRON];
    long n = read_proc_file(ENVIRON_PATH, env, sizeof env);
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
    if (read_proc_file(COMM_PATH, comm, sizeof comm) <= 0)
        return 0;
    return s_contains(comm, "dji_glasses");
}

static int supported_build(void)
{
    static char prop[MAX_ENVIRON];
    if (read_proc_file(BUILD_PROP, prop, sizeof prop) <= 0)
        return 0;
    return prop_has_line(prop, "ro.product.device", EXPECTED_DEVICE) &&
           prop_has_line(prop, "ro.build.version.incremental", G2_ODJI_BUILD);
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
int g2_odji_parse_entry(const char *filename, const char *first_line,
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
            char path[MAX_PATH], line[160];
            entry_t e;
            m_copy(&reclen, dbuf + pos + 16, 2);
            m_copy(&dtype, dbuf + pos + 18, 1);
            if (reclen < 20 || pos + (long)reclen > n)
                break;
            name = dbuf + pos + 19;
            pos += reclen;
            if (dtype == DT_DIR || dtype == DT_LNK)
                continue;
            if (!s_ends(name, ".sh") || name[0] == '.')
                continue;
            s_copy(path, sizeof path, OS_DIR "/");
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
            if (read_regular_file(path, line, sizeof line) > 0) {
                int k = 0;
                while (line[k] && line[k] != '\n' && line[k] != '\r')
                    k++;
                line[k] = '\0';
            } else {
                continue;
            }
            if (g2_odji_parse_entry(name, line, e.id, sizeof e.id, e.label, sizeof e.label))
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
    n = read_regular_file(SELECT_PATH, buf, sizeof buf);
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

#ifdef G2_ODJI_MENU_TEST
static char g_test_selected[MAX_ID + 1];
static int g_test_reboots;
#endif

static int write_selection(const char *id)
{
#ifdef G2_ODJI_MENU_TEST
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
    return sys_renameat(AT_FDCWD, tmp, AT_FDCWD, SELECT_PATH) == 0;
#endif
}

static void do_reboot(void)
{
#ifdef G2_ODJI_MENU_TEST
    g_test_reboots++;
#else
    sys_reboot();
#endif
}

/* ---- stock EW menu injection (G2 CoreOutline layout) ------------------- */

typedef void (*fn_voidp)(void *);
typedef void *(*fn_newstr)(const char *);
typedef int (*fn_size)(void *);
typedef void *(*fn_at)(void *, int);
typedef int (*fn_pcreate)(unsigned long *, const void *, void *(*)(void *), void *);
typedef int (*fn_dladdr)(const void *, void *);

static fn_voidp g_orig_reload;
static fn_voidp g_orig_dismiss;
static fn_newstr g_new_str;
static fn_dladdr g_dladdr;
static void *g_ew_base;
static void *g_main_vmt;
static void *g_more_vmt;
static int g_patched_main;
static int g_patched_more;

typedef struct {
    void *self;
    void *ds;
    void *ds_vmt[32];
    fn_size orig_size;
    fn_at orig_at;
    int wrapped;
    int prepared;
    int rows;
    char ids[MAX_ROWS][MAX_ID + 1];
    char labels[MAX_ROWS][MAX_LABEL + 1];
    unsigned char items[MAX_ROWS][256] __attribute__((aligned(8)));
    unsigned char acts[MAX_ROWS][64] __attribute__((aligned(8)));
    int markers[MAX_ROWS];
    void *title_obj[MAX_ROWS];
    char title_txt[MAX_ROWS][MAX_TITLE];
    void *sub_obj[MAX_ROWS];
    char sub_txt[MAX_ROWS][MAX_SUB];
} menu_state_t;

static menu_state_t g_menus[MAX_MENUS];

static menu_state_t *state_for_self(void *self)
{
    int i;
    for (i = 0; i < MAX_MENUS; i++)
        if (g_menus[i].self == self)
            return &g_menus[i];
    for (i = 0; i < MAX_MENUS; i++) {
        if (!g_menus[i].self) {
            m_zero(&g_menus[i], sizeof g_menus[i]);
            g_menus[i].self = self;
            return &g_menus[i];
        }
    }
    return NULL;
}

static menu_state_t *state_for_ds(void *ds)
{
    int i;
    for (i = 0; i < MAX_MENUS; i++)
        if (g_menus[i].wrapped && g_menus[i].ds == ds)
            return &g_menus[i];
    return NULL;
}

static int wrap_size(void *ds)
{
    menu_state_t *ms = state_for_ds(ds);
    if (!ms || !ms->orig_size)
        return 0;
    if (ms->prepared)
        return ms->orig_size(ds) + ms->rows;
    return ms->orig_size(ds);
}

static void *wrap_at(void *ds, int index)
{
    menu_state_t *ms = state_for_ds(ds);
    if (!ms || !ms->orig_at)
        return NULL;
    if (ms->prepared && index >= 0 && index < ms->rows)
        return ms->items[index];
    return ms->orig_at(ds, index - (ms->prepared ? ms->rows : 0));
}

static void prepare_row_title(menu_state_t *ms, int row, const char *id,
                              const char *label)
{
    char title[MAX_TITLE];
    char sub[MAX_SUB];
    int n = 0, i = 0;
    const char *prefix = "ODJI: ";
    while (prefix[n] && n + 1 < MAX_TITLE) {
        title[n] = prefix[n];
        n++;
    }
    while (label[i] && n + 1 < MAX_TITLE)
        title[n++] = label[i++];
    title[n] = '\0';
    s_copy(sub, sizeof sub, selection_matches(id) ? "Current" : "Select OS");
    if (!ms->title_obj[row] || !s_eq(ms->title_txt[row], title)) {
        void *s = g_new_str ? g_new_str(title) : NULL;
        if (s) {
            ms->title_obj[row] = s;
            s_copy(ms->title_txt[row], sizeof ms->title_txt[row], title);
        }
    }
    if (!ms->sub_obj[row] || !s_eq(ms->sub_txt[row], sub)) {
        void *s = g_new_str ? g_new_str(sub) : NULL;
        if (s) {
            ms->sub_obj[row] = s;
            s_copy(ms->sub_txt[row], sizeof ms->sub_txt[row], sub);
        }
    }
}

static void menu_action(void *obj);

static int prepare_items(menu_state_t *ms, void *ds)
{
    int n, rows, i;
    void *tmpl;
    unsigned long *tp;
    ms->prepared = 0;
    if (!g_new_str || !ms->orig_size || !ms->orig_at)
        return 0;
    n = ms->orig_size(ds);
    if (n < 1)
        return 0;
    tmpl = ms->orig_at(ds, 0);
    if (!tmpl)
        return 0;
#ifdef G2_ODJI_MENU_TEST
    scan_entries();
    read_selection();
#else
    g_scan_ready = 0;
    g_selection_ready = 0;
    scan_entries();
    read_selection();
#endif
    rows = 1 + g_nentries;
    if (rows > MAX_ROWS)
        rows = MAX_ROWS;
    tp = (unsigned long *)tmpl;
    for (i = 0; i < rows; i++) {
        const char *id = i == 0 ? "stock" : g_entries[i - 1].id;
        const char *label = i == 0 ? "Stock" : g_entries[i - 1].label;
        unsigned long *act = (unsigned long *)ms->acts[i];
        unsigned long *item = (unsigned long *)ms->items[i];
        if (tp[4])
            m_copy(ms->acts[i], (const void *)tp[4], sizeof ms->acts[i]);
        else
            m_zero(ms->acts[i], sizeof ms->acts[i]);
        act[4] = (unsigned long)&ms->markers[i];
        act[5] = (unsigned long)menu_action;
        ms->markers[i] = i;
        m_copy(ms->items[i], tmpl, sizeof ms->items[i]);
        item[4] = (unsigned long)ms->acts[i];
        if (tp[5])
            item[5] = tp[5];
        prepare_row_title(ms, i, id, label);
        if (!ms->title_obj[i] || !ms->sub_obj[i])
            return 0;
        item[16] = (unsigned long)ms->title_obj[i];
        item[17] = (unsigned long)ms->sub_obj[i];
        s_copy(ms->ids[i], sizeof ms->ids[i], id);
        s_copy(ms->labels[i], sizeof ms->labels[i], label);
    }
    ms->rows = rows;
    ms->prepared = 1;
    return 1;
}

static int wrap_ds(menu_state_t *ms, void *ds)
{
    void **v;
    int i;
    if (!ds)
        return 0;
    v = *(void ***)ds;
    if (!v || !v[DS_SIZE] || !v[DS_AT])
        return 0;
    ms->ds = ds;
    ms->orig_size = (fn_size)v[DS_SIZE];
    ms->orig_at = (fn_at)v[DS_AT];
    for (i = 0; i < 32; i++)
        ms->ds_vmt[i] = v[i];
    ms->ds_vmt[DS_SIZE] = (void *)wrap_size;
    ms->ds_vmt[DS_AT] = (void *)wrap_at;
    *(void ***)ds = ms->ds_vmt;
    ms->wrapped = 1;
    ms->prepared = 0;
    return 1;
}

static void hook_reload(void *self)
{
    menu_state_t *ms = state_for_self(self);
    void *ds = NULL;
    if (ms)
        ds = *(void **)((char *)self + DS_OFFSET);
    if (ms && ds) {
        if (!ms->wrapped || ms->ds != ds)
            wrap_ds(ms, ds);
        if (ms->wrapped && ms->ds == ds)
            prepare_items(ms, ds);
    }
    /* G2 MxBindableAbstractMenu_Reload iterates the wrapped DataSource and
     * tail-calls v[SLOT_POST] (MxBindableMenu_Postreload) directly on its
     * CoreOutline (+0xaa0). Do not call Postreload a second time. */
    if (g_orig_reload)
        g_orig_reload(self);
}

static void hook_dismiss(void *self)
{
    if (g_orig_dismiss)
        g_orig_dismiss(self);
}

static void menu_action(void *obj)
{
    int mi, row, i;
    menu_state_t *found = NULL;
    int found_row = -1;
    for (mi = 0; mi < MAX_MENUS && !found; mi++) {
        menu_state_t *ms = &g_menus[mi];
        if (!ms->self)
            continue;
        for (i = 0; i < ms->rows; i++) {
            if (obj == (void *)&ms->markers[i]) {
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
    if (write_selection(found->ids[row])) {
        if (s_eq(found->ids[row], "stock"))
            log_line("selected stock");
        else {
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
    if (!v[SLOT_RELOAD] || !v[SLOT_POST])
        return 0;
    r = patch_slot(v, SLOT_RELOAD, (void *)hook_reload, (void **)&g_orig_reload);
    d = patch_slot(v, SLOT_DISMISS, (void *)hook_dismiss, (void **)&g_orig_dismiss);
    if (r && d) {
        *patched = 1;
        return 1;
    }
    return 0;
}

static void *lookup_symbol(void *handle, const char *name)
{
    void *p = handle ? dlsym(handle, name) : NULL;
    if (!p)
        p = dlsym(RTLD_DEFAULT_HANDLE, name);
    return p;
}

static int resolve_ew(void)
{
    void *gls_handle, *rte_handle;
    void *reload;
    void *info[4];
    if (!g_dladdr)
        return 0;
    gls_handle = dlopen("/system/lib64/libew_gls.so", RTLD_NOW | RTLD_NOLOAD);
    if (!gls_handle)
        gls_handle = dlopen("libew_gls.so", RTLD_NOW | RTLD_NOLOAD);
    rte_handle = dlopen("/system/lib64/libewrte_gfx_soft.11.00.so", RTLD_NOW | RTLD_NOLOAD);
    if (!rte_handle)
        rte_handle = dlopen("libewrte_gfx_soft.11.00.so", RTLD_NOW | RTLD_NOLOAD);
    g_new_str = (fn_newstr)lookup_symbol(gls_handle, "EwNewStringAnsi");
    if (!g_new_str)
        g_new_str = (fn_newstr)lookup_symbol(rte_handle, "EwNewStringAnsi");
    reload = lookup_symbol(gls_handle, "MxBindableAbstractMenu_Reload");
    if (!g_new_str || !reload)
        return 0;
    info[0] = info[1] = info[2] = info[3] = NULL;
    if (g_dladdr(reload, info) == 0 || !info[1])
        return 0;
    g_ew_base = info[1];
    return 1;
}

static void refresh_vmts(void)
{
    void *m, *o;
    if (!g_ew_base)
        return;
    m = *(void **)((char *)g_ew_base + GOT_MAIN);
    o = *(void **)((char *)g_ew_base + GOT_MORE);
    if (m)
        g_main_vmt = m;
    if (o)
        g_more_vmt = o;
}

static void *late_thread(void *arg)
{
    int i;
    (void)arg;
    for (i = 0; i < 160; i++) {
        sys_sleep_ms(250);
        if (!g_ew_base || !g_new_str) {
            if (!resolve_ew())
                continue;
        }
        refresh_vmts();
        if (g_main_vmt && ((void **)g_main_vmt)[SLOT_RELOAD])
            patch_menu(g_main_vmt, &g_patched_main);
        if (g_more_vmt && ((void **)g_more_vmt)[SLOT_RELOAD])
            patch_menu(g_more_vmt, &g_patched_more);
        if (g_patched_main && (g_patched_more || !g_more_vmt)) {
            log_line("stock menu patched");
            return NULL;
        }
    }
    log_line("stock menu patch timeout");
    return NULL;
}

__attribute__((constructor))
static void g2_odji_menu_init(void)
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

#ifdef G2_ODJI_MENU_TEST
void g2_odji_test_reset(void)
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
    g_orig_reload = NULL;
    g_orig_dismiss = NULL;
}

int g2_odji_test_prop_has_line(const char *buf, const char *key, const char *val)
{
    return prop_has_line(buf, key, val);
}

void g2_odji_test_set_entries(const char *const *ids, const char *const *labels, int n)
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

void g2_odji_test_set_selection(const char *s)
{
    s_copy(g_selection, sizeof g_selection, s ? s : "");
    g_selection_ready = 1;
    g_scan_ready = 1;
}

void g2_odji_test_set_newstr(void *f)
{
    g_new_str = (fn_newstr)f;
}

int g2_odji_test_prepare(int menu_idx, void *ds, void *self, void *orig_size, void *orig_at)
{
    menu_state_t *ms;
    if (menu_idx < 0 || menu_idx >= MAX_MENUS)
        return 0;
    ms = &g_menus[menu_idx];
    m_zero(ms, sizeof *ms);
    ms->self = self;
    ms->ds = ds;
    ms->orig_size = (fn_size)orig_size;
    ms->orig_at = (fn_at)orig_at;
    ms->wrapped = 1;
    return prepare_items(ms, ds);
}

int g2_odji_test_wrap_size(int menu_idx, void *ds)
{
    (void)menu_idx;
    return wrap_size(ds);
}

void *g2_odji_test_wrap_at(int menu_idx, void *ds, int index)
{
    (void)menu_idx;
    return wrap_at(ds, index);
}

const char *g2_odji_test_row_id(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= MAX_MENUS || row < 0 || row >= g_menus[menu_idx].rows)
        return NULL;
    return g_menus[menu_idx].ids[row];
}

const char *g2_odji_test_row_title(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= MAX_MENUS || row < 0 || row >= g_menus[menu_idx].rows)
        return NULL;
    return g_menus[menu_idx].title_txt[row];
}

const char *g2_odji_test_row_sub(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= MAX_MENUS || row < 0 || row >= g_menus[menu_idx].rows)
        return NULL;
    return g_menus[menu_idx].sub_txt[row];
}

void *g2_odji_test_item(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= MAX_MENUS || row < 0 || row >= g_menus[menu_idx].rows)
        return NULL;
    return g_menus[menu_idx].items[row];
}

int g2_odji_test_action(int menu_idx, int row)
{
    if (menu_idx < 0 || menu_idx >= MAX_MENUS || row < 0 || row >= g_menus[menu_idx].rows)
        return 0;
    menu_action((void *)&g_menus[menu_idx].markers[row]);
    return 1;
}

const char *g2_odji_test_selected(void) { return g_test_selected; }
int g2_odji_test_reboots(void) { return g_test_reboots; }
#endif
