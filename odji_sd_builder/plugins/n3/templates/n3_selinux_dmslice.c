/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 LAP87 (OpenDJI PR #92, https://github.com/LAP87/OpenDJI).
 * Adapted for ODJI SD Builder's optional N3 runtime SELinux helper.
 */
/*
 * n3_selinux_dmslice: expose a slice of an unmounted block device as its own
 * dm-linear device. The N3 kernel has no loop driver, so this is how an image
 * stored inside a partition gets a block device that can be mounted.
 *
 * Usage:
 *   n3_selinux_dmslice map <name> ro|rw <blkdev> <start_sectors> <len_sectors>
 *   n3_selinux_dmslice remove <name>
 * Sectors are 512 bytes. On success map prints "dev <major>:<minor> <mode>".
 *
 * The new device covers only the requested slice, so writes to it cannot reach
 * the rest of the partition. A mounted <blkdev> is refused.
 *
 * Build: aarch64-linux-android28-clang -O2 -static -s -o n3_selinux_dmslice n3_selinux_dmslice.c
 */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <linux/dm-ioctl.h>

#define BUFSZ 16384
static char buf[BUFSZ];

static struct dm_ioctl *hdr(const char *name, unsigned flags) {
	memset(buf, 0, BUFSZ);
	struct dm_ioctl *io = (struct dm_ioctl *)buf;
	io->version[0] = DM_VERSION_MAJOR;
	io->data_size = BUFSZ;
	io->data_start = sizeof(*io);
	io->flags = flags;
	strncpy(io->name, name, DM_NAME_LEN - 1);
	return io;
}

static int dm(int fd, unsigned long cmd, struct dm_ioctl *io, const char *what) {
	if (ioctl(fd, cmd, io) < 0) {
		perror(what);
		return -1;
	}
	return 0;
}

static int mounted(const char *dev) {
	FILE *m = fopen("/proc/mounts", "r");
	if (!m)
		return 0;
	char line[1024], src[512];
	int hit = 0;
	while (fgets(line, sizeof line, m))
		if (sscanf(line, "%511s", src) == 1 && !strcmp(src, dev))
			hit = 1;
	fclose(m);
	return hit;
}

static int map(int ctl_fd, int argc, char **argv) {
	if (argc != 7) {
		fprintf(stderr, "map <name> ro|rw <blkdev> <start_sectors> <len_sectors>\n");
		return 2;
	}
	const char *name = argv[2], *mode = argv[3], *blkdev = argv[4];
	unsigned flags;
	if (!strcmp(mode, "rw"))
		flags = 0;
	else if (!strcmp(mode, "ro"))
		flags = DM_READONLY_FLAG;
	else {
		fprintf(stderr, "mode must be ro or rw\n");
		return 2;
	}

	struct stat st;
	if (stat(blkdev, &st) < 0) {
		perror("stat");
		return 1;
	}
	if (!S_ISBLK(st.st_mode)) {
		fprintf(stderr, "%s is not a block device\n", blkdev);
		return 1;
	}
	if (mounted(blkdev)) {
		fprintf(stderr, "%s is mounted, refusing\n", blkdev);
		return 1;
	}
	unsigned long long start = strtoull(argv[5], NULL, 0), len = strtoull(argv[6], NULL, 0);
	if (!len) {
		fprintf(stderr, "len_sectors must be > 0\n");
		return 2;
	}

	if (dm(ctl_fd, DM_DEV_CREATE, hdr(name, flags), "DM_DEV_CREATE"))
		return 1;

	/* One linear target: sectors 0..len of the new device map to start.. of blkdev. */
	struct dm_ioctl *io = hdr(name, flags);
	struct dm_target_spec *t = (struct dm_target_spec *)(buf + sizeof(*io));
	t->length = len;
	strcpy(t->target_type, "linear");
	char *param = (char *)(t + 1);
	sprintf(param, "%u:%u %llu", major(st.st_rdev), minor(st.st_rdev), start);
	t->next = (sizeof(*t) + strlen(param) + 1 + 7) & ~7UL;
	io->target_count = 1;
	if (dm(ctl_fd, DM_TABLE_LOAD, io, "DM_TABLE_LOAD"))
		goto fail;

	/* DM_DEV_SUSPEND without the suspend flag resumes, which activates the table. */
	io = hdr(name, 0);
	if (dm(ctl_fd, DM_DEV_SUSPEND, io, "DM_DEV_SUSPEND"))
		goto fail;
	printf("dev %u:%u %s\n", major(io->dev), minor(io->dev), mode);
	return 0;
fail:
	dm(ctl_fd, DM_DEV_REMOVE, hdr(name, 0), "DM_DEV_REMOVE");
	return 1;
}

int main(int argc, char **argv) {
	if (argc < 3) {
		fprintf(stderr, "usage: %s map <name> ro|rw <blkdev> <start_sectors> <len_sectors>\n"
		                "       %s remove <name>\n", argv[0], argv[0]);
		return 2;
	}
	int ctl_fd = open("/dev/device-mapper", O_RDWR);
	if (ctl_fd < 0) {
		perror("open /dev/device-mapper");
		return 1;
	}
	if (!strcmp(argv[1], "remove"))
		return dm(ctl_fd, DM_DEV_REMOVE, hdr(argv[2], 0), "DM_DEV_REMOVE") ? 1 : 0;
	if (!strcmp(argv[1], "map"))
		return map(ctl_fd, argc, argv);
	fprintf(stderr, "unknown command: %s\n", argv[1]);
	return 2;
}
