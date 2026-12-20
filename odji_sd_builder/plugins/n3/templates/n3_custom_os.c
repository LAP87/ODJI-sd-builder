/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 ODJI SD Builder contributors.
 *
 * Generic custom-OS handoff preload carrier for the N3 SD OS init profile.
 * Built as a freestanding AArch64 shared library and loaded into the stock
 * /system/bin/dji_glasses carrier service so the handoff script runs in the
 * stock dji_services SELinux domain without adding policy.
 *
 * Fail-closed contract:
 *   - Requires N3_CUSTOM_OS=1, euid 0, and N3_CUSTOM_OS_SCRIPT pointing to a
 *     readable regular file under /data/n3/ ending in .sh.
 *   - Removes LD_PRELOAD from the child environment (prevents recursion) and
 *     execs /system/bin/sh <script> boot.
 *   - On any missing/invalid prerequisite, exits silently leaving the stock
 *     UI (already armed by sdsvc.x on boot) untouched.
 */
#include <stddef.h>
#include <stdint.h>

#define ENV_MARKER "N3_CUSTOM_OS=1"
#define ENV_SCRIPT "N3_CUSTOM_OS_SCRIPT="
#define DATA_PREFIX "/data/"
#define VENDOR_PREFIX "/vendor/"
#define SHELL_PATH "/system/bin/sh"

#define AT_FDCWD (-100L)
#define O_RDONLY 0L
#define O_CLOEXEC 02000000L
#define O_NOFOLLOW 0100000L
#define S_IFMT 0170000U
#define S_IFREG 0100000U

#define NR_openat 56L
#define NR_close 57L
#define NR_fstat 80L
#define NR_exit_group 94L
#define NR_geteuid 175L
#define NR_execve 221L

#define MAX_ENV 128
#define MAX_SCRIPT 120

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

extern char **environ;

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
static void n3_custom_os_handoff(void)
{
    char **env = environ;
    char *child_env[MAX_ENV];
    char *script = NULL;
    int child_count = 0;
    long fd;
    struct kstat st;

    if (!env || sc0(NR_geteuid) != 0)
        sc1(NR_exit_group, 0);

    for (char **entry = env; *entry; entry++) {
        if (equals(*entry, ENV_MARKER))
            continue;
        if (starts_with(*entry, ENV_SCRIPT)) {
            const char *candidate = *entry + sizeof(ENV_SCRIPT) - 1;
            if (!valid_script(candidate))
                sc1(NR_exit_group, 0);
            if (script && !equals(script, candidate))
                sc1(NR_exit_group, 0);
            script = (char *)candidate;
        }
    }
    if (!script)
        sc1(NR_exit_group, 0);

    /* Confirm the marker is present (env has only our init service value). */
    int marked = 0;
    for (char **entry = env; *entry; entry++) {
        if (equals(*entry, ENV_MARKER))
            marked = 1;
    }
    if (!marked)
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

    for (char **entry = env; *entry; entry++) {
        if (starts_with(*entry, "LD_PRELOAD="))
            continue;
        if (child_count >= MAX_ENV - 1)
            sc1(NR_exit_group, 0);
        child_env[child_count++] = *entry;
    }
    child_env[child_count] = NULL;

    char *const argv[] = {
        (char *)SHELL_PATH,
        script,
        (char *)"boot",
        NULL,
    };
    sc3(NR_execve, (long)SHELL_PATH, (long)argv, (long)child_env);
    sc1(NR_exit_group, 1);
}
