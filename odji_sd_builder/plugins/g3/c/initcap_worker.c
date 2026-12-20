/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
/* MIT License — Clean-room one-shot pre-free kernel .init capture helper.
 *
 * Runs as a short-lived standalone process (uid 0, dji_services domain) during
 * early boot before start_dji_system.sh triggers `cat /proc/deferred_initcalls`
 * (which calls free_initmem() on physical 0xEE0000..0xF6FFFF, 576 KiB).
 *
 * Read-only on /dev/mem (zero kernel memory writes, stays SELinux Enforcing).
 * Armed strictly by a root-owned 0600 file at /blackbox/g3_initcap.arm
 * containing the exact 14-byte token "g3-initcap-v1\n".
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define ARM_PATH "/blackbox/g3_initcap.arm"
#define ARM_TOKEN "g3-initcap-v1\n"
#define ARM_TOKEN_LEN 14
#define OUT_TMP "/blackbox/g3_initcap.bin.tmp"
#define OUT_PATH "/blackbox/g3_initcap.bin"
#define LOG_PATH "/blackbox/g3_initcap.log"
#define KMSG_PATH "/dev/kmsg"

#define UDC_PATH "/sys/kernel/config/usb_gadget/g1/UDC"
#define OTG_STR_PATH "/sys/class/typec_usb_0/typec_usb/otg_state_str"
#define OTG_SET_PATH "/sys/class/typec_usb_0/typec_usb/otg_state"

#define CAPTURE_PHYS 0x00EE0000ULL
#define CAPTURE_LEN 589824ULL /* 576 KiB */

static void log_line(const char *msg)
{
    size_t len = strlen(msg);
    int fd = open(LOG_PATH, O_WRONLY | O_CREAT | O_APPEND | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0) {
        (void)write(fd, msg, len);
        (void)write(fd, "\n", 1);
        close(fd);
    }
    fd = open(KMSG_PATH, O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        (void)write(fd, msg, len);
        (void)write(fd, "\n", 1);
        close(fd);
    }
}

static void read_uptime(char *buf, size_t cap)
{
    int fd = open("/proc/uptime", O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        snprintf(buf, cap, "-1");
        return;
    }
    ssize_t n = read(fd, buf, cap - 1);
    close(fd);
    if (n <= 0) {
        snprintf(buf, cap, "-1");
        return;
    }
    buf[n] = '\0';
    for (ssize_t i = 0; i < n; i++) {
        if (buf[i] == ' ' || buf[i] == '\n' || buf[i] == '\r') {
            buf[i] = '\0';
            break;
        }
    }
}

static int check_trusted_arm(void)
{
    int fd = open(ARM_PATH, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) {
        return 0;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_uid != 0 || (st.st_mode & 0022) != 0) {
        close(fd);
        return 0;
    }
    char tok[32];
    ssize_t n = read(fd, tok, sizeof(tok));
    close(fd);
    return n == ARM_TOKEN_LEN && memcmp(tok, ARM_TOKEN, ARM_TOKEN_LEN) == 0;
}

static int read_small_file(const char *path, char *buf, size_t cap)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        return -1;
    }
    ssize_t n = read(fd, buf, cap - 1);
    close(fd);
    if (n < 0) {
        return -1;
    }
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) {
        buf[--n] = '\0';
    }
    return (int)n;
}

static void wake_usb_gadget_if_idle(void)
{
    /* When dji_sys starts before icc.ko loads (due to the /data/remote_cache pad),
     * it can miss the MCU Type-C plug event and leave typec-dji-otg in "idle"
     * even after setup_usb.sh binds g1 to f9100000.usb. Wait for UDC binding
     * and write "1\n" to otg_state if still idle so USB enumerates cleanly. */
    char udc[64];
    char state[32];
    for (int i = 0; i < 100; i++) {
        if (read_small_file(UDC_PATH, udc, sizeof(udc)) > 0) {
            usleep(500000);
            if (read_small_file(OTG_STR_PATH, state, sizeof(state)) > 0 &&
                strcmp(state, "idle") == 0) {
                int fd = open(OTG_SET_PATH, O_WRONLY | O_CLOEXEC);
                if (fd >= 0) {
                    ssize_t w = write(fd, "1\n", 2);
                    close(fd);
                    char msg[128];
                    char up[32];
                    read_uptime(up, sizeof(up));
                    snprintf(msg, sizeof(msg),
                             "G3_INITCAP usb_wake udc=%s write=%zd uptime=%s",
                             udc, w, up);
                    log_line(msg);
                }
            }
            return;
        }
        usleep(200000);
    }
}

static int dump_init_region(void)
{
    char t0[32];
    char t1[32];
    read_uptime(t0, sizeof(t0));

    int mem = open("/dev/mem", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (mem < 0) {
        char msg[128];
        snprintf(msg, sizeof(msg), "G3_INITCAP fail open(/dev/mem) errno=%d uptime=%s", errno, t0);
        log_line(msg);
        return -1;
    }

    int out = open(OUT_TMP, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (out < 0) {
        int e = errno;
        close(mem);
        char msg[128];
        snprintf(msg, sizeof(msg), "G3_INITCAP fail open(out) errno=%d uptime=%s", e, t0);
        log_line(msg);
        return -1;
    }

    unsigned char buf[4096];
    uint64_t done = 0;
    while (done < CAPTURE_LEN) {
        size_t want = (size_t)(CAPTURE_LEN - done);
        if (want > sizeof(buf)) {
            want = sizeof(buf);
        }
        ssize_t n = pread(mem, buf, want, (off_t)(CAPTURE_PHYS + done));
        if (n <= 0) {
            int e = errno;
            close(out);
            close(mem);
            (void)unlink(OUT_TMP);
            char msg[128];
            snprintf(msg, sizeof(msg), "G3_INITCAP fail pread off=0x%llx errno=%d",
                     (unsigned long long)(CAPTURE_PHYS + done), e);
            log_line(msg);
            return -1;
        }
        ssize_t off = 0;
        while (off < n) {
            ssize_t w = write(out, buf + off, (size_t)(n - off));
            if (w <= 0) {
                int e = errno;
                close(out);
                close(mem);
                (void)unlink(OUT_TMP);
                char msg[128];
                snprintf(msg, sizeof(msg), "G3_INITCAP fail write errno=%d", e);
                log_line(msg);
                return -1;
            }
            off += w;
        }
        done += (uint64_t)n;
    }

    if (fsync(out) != 0) {
        int e = errno;
        close(out);
        close(mem);
        (void)unlink(OUT_TMP);
        char msg[128];
        snprintf(msg, sizeof(msg), "G3_INITCAP fail fsync errno=%d", e);
        log_line(msg);
        return -1;
    }
    close(out);
    close(mem);

    if (rename(OUT_TMP, OUT_PATH) != 0) {
        int e = errno;
        (void)unlink(OUT_TMP);
        char msg[128];
        snprintf(msg, sizeof(msg), "G3_INITCAP fail rename errno=%d", e);
        log_line(msg);
        return -1;
    }

    (void)unlink(ARM_PATH);
    read_uptime(t1, sizeof(t1));

    char msg[160];
    snprintf(msg, sizeof(msg), "G3_INITCAP ok bytes=%llu phys=0x%llx uptime=%s..%s",
             (unsigned long long)done, (unsigned long long)CAPTURE_PHYS, t0, t1);
    log_line(msg);
    return 0;
}

int main(void)
{
    if (geteuid() != 0) {
        return 0;
    }
    if (!check_trusted_arm()) {
        return 0;
    }
    int rc = dump_init_region();
    wake_usb_gadget_if_idle();
    return rc == 0 ? 0 : 1;
}
