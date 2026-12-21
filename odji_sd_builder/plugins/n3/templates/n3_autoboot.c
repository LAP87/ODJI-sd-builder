/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 ODJI SD Builder contributors.
 *
 * Persistent N3 SD-OS autoboot preload for /vendor/n3sd.so.
 *
 * Loaded into the stock /system/bin/dji_glasses carrier service by
 * /vendor/n3sd_boot.rc (loaded from RAM by the stock /cache/upgrade_test
 * saved-command trigger).  When N3_SD_AUTOBOOT=1, the constructor removes the
 * preload/marker from the child environment and execs
 * /system/bin/sh /vendor/n3sd_autoboot.sh in the stock dji_services domain.
 *
 * Freestanding AArch64 (no libc): reads /proc/self/environ directly with raw
 * syscalls, like n3_custom_os.c.  Any other process preloaded with this
 * library simply returns and runs normally regardless of environment size.
 */
#include <stddef.h>
#include <stdint.h>

#define ENV_MARKER "N3_SD_AUTOBOOT=1"
#define ENV_PREFIX "N3_SD_AUTOBOOT="
#define SHELL_PATH "/system/bin/sh"
#define SCRIPT_PATH "/vendor/n3sd_autoboot.sh"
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

#define MAX_ENV 256
#define MAX_ENVIRON 16384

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

__attribute__((constructor))
static void n3_autoboot_ctor(void)
{
    long fd;
    long n = 0;
    int marked = 0;
    int child_count = 0;
    int env_overflow = 0;
    struct kstat st;

    fd = sc3(NR_openat, AT_FDCWD, (long)ENVIRON_PATH, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return;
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
        int terminated = end < env_buf + n;
        *end = '\0';
        if (end == p) {
            p++;
            continue;
        }
        if (equals(p, ENV_MARKER)) {
            marked = 1;
            p = terminated ? end + 1 : end;
            continue;
        }
        if (starts_with(p, ENV_PREFIX) || starts_with(p, "LD_PRELOAD=")) {
            p = terminated ? end + 1 : end;
            continue;
        }
        if (child_count >= MAX_ENV - 1) {
            env_overflow = 1;
            p = terminated ? end + 1 : end;
            continue;
        }
        child_env[child_count++] = p;
        p = terminated ? end + 1 : end;
    }
    child_env[child_count] = NULL;

    /* Normal dji_glasses or any other preloaded process: do nothing. */
    if (!marked)
        return;
    if (env_overflow || sc0(NR_geteuid) != 0)
        sc1(NR_exit_group, 0);

    /* Fail closed unless the launcher is a readable regular file (no symlink). */
    fd = sc3(NR_openat, AT_FDCWD, (long)SCRIPT_PATH, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        sc1(NR_exit_group, 127);
    if (sc2(NR_fstat, fd, (long)&st) < 0) {
        sc1(NR_close, fd);
        sc1(NR_exit_group, 127);
    }
    sc1(NR_close, fd);
    if ((st.st_mode & S_IFMT) != S_IFREG)
        sc1(NR_exit_group, 127);

    char *const argv[] = {
        (char *)SHELL_PATH,
        (char *)SCRIPT_PATH,
        NULL,
    };
    sc3(NR_execve, (long)SHELL_PATH, (long)argv, (long)child_env);
    sc1(NR_exit_group, 127);
}
