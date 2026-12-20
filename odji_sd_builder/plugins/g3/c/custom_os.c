/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 *
 * Generic clean-room custom-OS handoff preload carrier for the G3 SD OS init
 * profile (adapted from the N3 clean-room preload carrier). Built as a
 * freestanding AArch64 shared library and loaded into the stock
 * /system/bin/dji_glasses carrier service so the handoff script runs in the
 * stock dji_services SELinux domain without adding policy.
 *
 * Fail-closed contract:
 *   - Reads /proc/self/environ directly (a freestanding preload cannot rely on
 *     a resolved libc `environ` symbol at constructor time).
 *   - Requires G3_CUSTOM_OS=1, euid 0, and G3_CUSTOM_OS_SCRIPT pointing to a
 *     readable regular file under /data/ or /vendor/ ending in .sh.
 *   - Removes LD_PRELOAD from the child environment (prevents recursion) and
 *     execs /system/bin/sh <script> boot.
 *   - On any missing/invalid prerequisite, exits silently leaving the stock
 *     UI (already armed by sdsvc.x on boot) untouched.
 */
#include <stddef.h>
#include <stdint.h>

#define ENV_MARKER "G3_CUSTOM_OS=1"
#define ENV_SCRIPT "G3_CUSTOM_OS_SCRIPT="
#define DATA_PREFIX "/data/"
#define VENDOR_PREFIX "/vendor/"
#define SHELL_PATH "/system/bin/sh"
#define ENVIRON_PATH "/proc/self/environ"

#define AT_FDCWD (-100L)
#define O_RDONLY 0L
#define O_CLOEXEC 02000000L
#define O_NOFOLLOW 0100000L
#define S_IFMT 0170000U
#define S_IFREG 0100000U

#define NR_openat 56L
#define NR_close 57L
#define NR_read 63L
#define NR_fstat 80L
#define NR_exit_group 94L
#define NR_geteuid 175L
#define NR_execve 221L

#define MAX_ENV 128
#define MAX_SCRIPT 120
#define MAX_ENVIRON 8192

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

static char env_buf[MAX_ENVIRON];
static char *child_env[MAX_ENV];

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

static int starts_with(const char *value, const char *prefix)
{
    while (*prefix) {
        if (*value != *prefix)
            return 0;
        value++;
        prefix++;
    }
    return 1;
}

static int equals(const char *a, const char *b)
{
    while (*a && *b) {
        if (*a != *b)
            return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static int valid_script(const char *path)
{
    size_t len = 0;
    int prev_dot = 0;
    int prev_slash = 0;
    if (!starts_with(path, DATA_PREFIX) && !starts_with(path, VENDOR_PREFIX))
        return 0;
    while (path[len]) {
        char c = path[len];
        if ((c == '.' && prev_dot) || (c == '/' && prev_slash) || c == '\\')
            return 0;
        prev_dot = c == '.';
        prev_slash = c == '/';
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-' ||
              c == '/'))
            return 0;
        len++;
        if (len >= MAX_SCRIPT)
            return 0;
    }
    return len > 0 && len > 8 &&
           path[len - 3] == '.' && path[len - 2] == 's' && path[len - 1] == 'h';
}

__attribute__((constructor))
static void g3_custom_os_handoff(void)
{
    char *script = NULL;
    int marked = 0;
    int child_count = 0;
    long fd;
    long n = 0;
    struct kstat st;

    if (sc0(NR_geteuid) != 0)
        sc1(NR_exit_group, 0);

    fd = sc3(NR_openat, AT_FDCWD, (long)ENVIRON_PATH, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        sc1(NR_exit_group, 0);
    while (n < MAX_ENVIRON - 1) {
        long got = sc3(NR_read, fd, (long)(env_buf + n), MAX_ENVIRON - 1 - n);
        if (got <= 0)
            break;
        n += got;
    }
    sc1(NR_close, fd);
    env_buf[n] = '\0';

    char *p = env_buf;
    while (p < env_buf + n) {
        char *end = p;
        while (end < env_buf + n && *end)
            end++;
        *end = '\0';
        if (end == p) {
            p++;
            continue;
        }
        if (equals(p, ENV_MARKER)) {
            marked = 1;
            p = end + 1;
            continue;
        }
        if (starts_with(p, ENV_SCRIPT)) {
            char *candidate = p + sizeof(ENV_SCRIPT) - 1;
            if (!valid_script(candidate))
                sc1(NR_exit_group, 0);
            if (script && !equals(script, candidate))
                sc1(NR_exit_group, 0);
            script = candidate;
            p = end + 1;
            continue;
        }
        if (starts_with(p, "LD_PRELOAD=")) {
            p = end + 1;
            continue;
        }
        if (child_count >= MAX_ENV - 1)
            sc1(NR_exit_group, 0);
        child_env[child_count++] = p;
        p = end + 1;
    }
    child_env[child_count] = NULL;

    if (!marked || !script)
        sc1(NR_exit_group, 0);

    fd = sc3(NR_openat, AT_FDCWD, (long)script, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        sc1(NR_exit_group, 0);
    if (sc2(NR_fstat, fd, (long)&st) < 0) {
        sc1(NR_close, fd);
        sc1(NR_exit_group, 0);
    }
    sc1(NR_close, fd);
    if ((st.st_mode & S_IFMT) != S_IFREG)
        sc1(NR_exit_group, 0);

    char *const argv[] = {
        (char *)SHELL_PATH,
        script,
        (char *)"boot",
        NULL,
    };
    sc3(NR_execve, (long)SHELL_PATH, (long)argv, (long)child_env);
    sc1(NR_exit_group, 1);
}
