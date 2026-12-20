/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define DIRECTORY "/dev/g3-sd-boot"
#define PACKAGE "/vendor/natartos/sd-boot"
#define ARM_SECONDS 30

static const struct sockaddr_un address = {
    .sun_family = AF_UNIX,
    .sun_path = DIRECTORY "/request.sock",
};

static int error(const char *operation) {
    perror(operation);
    return 1;
}

static int open_state(void) {
    int dir = open(DIRECTORY, O_RDONLY | O_NOFOLLOW | O_DIRECTORY | O_CLOEXEC);
    if (dir < 0) return -1;
    struct stat st;
    if (fstat(dir, &st) == 0 && st.st_uid == 0 && (st.st_mode & 0777) == 0700)
        return dir;
    close(dir);
    errno = EPERM;
    return -1;
}

static int detach_worker(void) {
    if (setsid() < 0 && getsid(0) != getpid()) return -1;

    /* The caller may be the GUI. Release any inherited display or DMA FDs. */
    DIR *fds = opendir("/proc/self/fd");
    if (!fds) return -1;
    int scan_fd = dirfd(fds);
    for (struct dirent *entry; (entry = readdir(fds));) {
        char *end;
        long fd = strtol(entry->d_name, &end, 10);
        if (*end == '\0' && fd > STDERR_FILENO && fd != scan_fd) close((int)fd);
    }
    return closedir(fds);
}

static void status(const char *message) {
    int fd = open("status.new", O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0) {
        perror("Write SD boot status");
        return;
    }
    int written = dprintf(fd, "%s\n", message);
    close(fd);
    if (written < 0 || rename("status.new", "status") < 0) {
        perror("Save SD boot status");
        unlink("status.new");
    }
}

static int listen_for_requests(void) {
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    unlink(address.sun_path);
    if (bind(fd, (const struct sockaddr *)&address, sizeof(address)) < 0) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    return fd;
}

static const char *run_handoff(void) {
    /* Replace only our own previous log, and leave stderr available on failure. */
    unlink("boot.log");
    int log = open("boot.log", O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (log < 0) return "Could not open boot.log. SD boot did not start.";
    pid_t pid = fork();
    if (pid == 0) {
        if (dup2(log, STDOUT_FILENO) < 0 || dup2(log, STDERR_FILENO) < 0)
            _exit(126);
        char *const argv[] = {"sh", PACKAGE "/run.sh", NULL};
        char *const env[] = {"PATH=/system/bin:/system/xbin", "LC_ALL=C", NULL};
        execve("/system/bin/sh", argv, env);
        perror("Start SD boot");
        _exit(126);
    }
    close(log);
    if (pid < 0) return "Could not start SD boot. Stock is still running.";
    pid_t waited;
    do {
        waited = waitpid(pid, NULL, 0);
    } while (waited < 0 && errno == EINTR);
    return "SD boot returned to the worker. See boot.log for cleanup and restoration.";
}

static int serve(int directory) {
    if (flock(directory, LOCK_EX | LOCK_NB) < 0) return error("Lock SD boot worker");
    if (fchdir(directory) < 0) return error("Enter SD boot directory");
    unlink("status.new");
    time_t deadline = 0;
    int socket_fd = listen_for_requests();
    if (socket_fd < 0) return error("Bind SD boot socket");
    status("Ready. Arm SD OS boot, then select Boot SD OS within 30 seconds.");

    for (;;) {
        struct timespec now;
        if (clock_gettime(CLOCK_BOOTTIME, &now) < 0) return error("Read stock uptime");
        if (deadline && now.tv_sec >= deadline) {
            deadline = 0;
            status("Confirmation expired. Arm SD OS boot again.");
        }
        struct pollfd request = {.fd = socket_fd, .events = POLLIN};
        int ready = poll(&request, 1, deadline ? 1000 : -1);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0) return error("Wait for SD boot request");
        if (ready == 0) continue;

        char command[2];
        ssize_t received = recv(socket_fd, command, sizeof(command), MSG_DONTWAIT);
        if (received != 1) continue;
        if (clock_gettime(CLOCK_BOOTTIME, &now) < 0) return error("Read stock uptime");
        if (command[0] == 'a') {
            deadline = now.tv_sec + ARM_SECONDS;
            status("Armed. Select Boot SD OS within 30 seconds.");
        } else if (command[0] == 'b' && deadline > now.tv_sec) {
            deadline = 0;
            /* Drop queued input so retrying a failed handoff always needs a new arm. */
            close(socket_fd);
            unlink(address.sun_path);
            status("Checking the SD boot bundle and card, then running stock cleanup.");
            const char *result = run_handoff();
            socket_fd = listen_for_requests();
            if (socket_fd < 0) return error("Rebind SD boot socket");
            status(result);
        } else if (command[0] == 'b') {
            deadline = 0;
            status("Boot request ignored. Arm SD OS boot first.");
        }
    }
}

int main(int argc, char **argv) {
    if (argc != 2 || (strcmp(argv[1], "serve") && strcmp(argv[1], "arm") && strcmp(argv[1], "boot"))) {
        fprintf(stderr, "Usage: %s serve|arm|boot\n", argv[0]);
        return 2;
    }
    if (geteuid() != 0) {
        fprintf(stderr, "SD boot needs an already-authorized root process.\n");
        return 1;
    }
    umask(077);
    int server = !strcmp(argv[1], "serve");
    if (server) {
        if (detach_worker() < 0) return error("Detach SD boot worker");
        if (mkdir(DIRECTORY, 0700) < 0 && errno != EEXIST)
            return error("Create SD boot state directory");
    }
    int dir = open_state();
    if (dir < 0) return error("Open root-only SD boot directory");
    if (server) return serve(dir);

    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return error("Open SD boot request socket");
    if (sendto(fd, argv[1], 1, 0, (const struct sockaddr *)&address, sizeof(address)) != 1)
        return error("Send to the independent SD boot worker");
    return 0;
}
