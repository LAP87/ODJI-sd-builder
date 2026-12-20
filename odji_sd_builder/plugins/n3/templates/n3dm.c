#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/dm-ioctl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#define FACTORY_OFF 0x0ULL
#define FACTORY_LEN 0x1000000ULL
#define CALI_OFF    0x1000000ULL
#define CALI_LEN    0x800000ULL
#define FACTORY_SECTOR 0ULL
#define CALI_SECTOR   0x8000ULL

static int logfd = -1;
static void logmsg(const char *fmt, ...) {
    char b[256];
    va_list ap; va_start(ap, fmt);
    int n = vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if ((size_t)n > sizeof b - 2) n = sizeof b - 2;
    b[n++] = '\n';
    if (logfd >= 0) { ssize_t r = write(logfd, b, n); (void)r; }
}

static int open_control(void) {
    int fd = open("/dev/mapper/control", O_RDWR | O_CLOEXEC);
    if (fd >= 0) return fd;
    fd = open("/dev/device-mapper", O_RDWR | O_CLOEXEC);
    if (fd >= 0) return fd;
    FILE *f = fopen("/sys/class/misc/device-mapper/dev", "r");
    if (!f) { logmsg("N3DM: no dm control dev: %s", strerror(errno)); return -1; }
    unsigned maj = 0, min = 0;
    int n = fscanf(f, "%u:%u", &maj, &min);
    fclose(f);
    if (n != 2) { logmsg("N3DM: bad dm control dev file"); return -1; }
    mkdir("/dev/mapper", 0755);
    unlink("/dev/mapper/control");
    if (mknod("/dev/mapper/control", S_IFCHR | 0600, makedev(maj, min)) != 0 && errno != EEXIST) {
        logmsg("N3DM: mknod control %u:%u failed: %s", maj, min, strerror(errno));
        return -1;
    }
    fd = open("/dev/mapper/control", O_RDWR | O_CLOEXEC);
    if (fd < 0) logmsg("N3DM: open control failed: %s", strerror(errno));
    return fd;
}

static int pwrite_all(int fd, const void *buf, size_t len, off_t off) {
    const char *p = buf;
    while (len) {
        ssize_t n = pwrite(fd, p, len, off);
        if (n < 0) { if (errno == EINTR) continue; return -1; }
        if (n == 0) { errno = EIO; return -1; }
        p += n; off += n; len -= n;
    }
    return 0;
}

static int magic_ok(int fd, off_t off) {
    char b[4];
    return pread(fd, b, 4, off) == 4 && memcmp(b, "UNR0", 4) == 0;
}

static int seed_from_file(int bfd, off_t off, uint64_t maxlen, const char *src, const char *label) {
    if (magic_ok(bfd, off)) {
        logmsg("N3DM: %s already seeded at 0x%llx", label, (unsigned long long)off);
        return 0;
    }
    int s = open(src, O_RDONLY | O_CLOEXEC);
    if (s < 0) {
        logmsg("N3DM: open %s failed: %s", src, strerror(errno));
        return -1;
    }
    char buf[1 << 20];
    uint64_t done = 0;
    while (done < maxlen) {
        ssize_t n = read(s, buf, sizeof buf);
        if (n < 0) { if (errno == EINTR) continue; logmsg("N3DM: read %s failed: %s", src, strerror(errno)); close(s); return -1; }
        if (n == 0) break;
        if (pwrite_all(bfd, buf, (size_t)n, off + (off_t)done) != 0) {
            logmsg("N3DM: write %s failed: %s", label, strerror(errno));
            close(s); return -1;
        }
        done += (uint64_t)n;
    }
    close(s);
    logmsg("N3DM: seeded %s %llu bytes at 0x%llx", label, (unsigned long long)done, (unsigned long long)off);
    if (done == 0) { errno = EINVAL; return -1; }
    return 0;
}

static void dm_hdr(char *buf, size_t len, const char *name, uint32_t data_size) {
    memset(buf, 0, len);
    struct dm_ioctl *d = (struct dm_ioctl *)buf;
    d->version[0] = 4; d->version[1] = 0; d->version[2] = 0;
    d->data_size = data_size;
    d->data_start = sizeof(struct dm_ioctl);
    strncpy(d->name, name, DM_NAME_LEN - 1);
}

static int create_linear(int cfd, const char *name, const char *dev, uint64_t start_sector, uint64_t sectors) {
    char *buf = calloc(1, 8192);
    if (!buf) return -1;
    struct dm_ioctl *d = (struct dm_ioctl *)buf;
    dm_hdr(buf, 8192, name, sizeof(struct dm_ioctl));
    if (ioctl(cfd, DM_DEV_CREATE, d) < 0) {
        logmsg("N3DM: DM_DEV_CREATE %s failed: %s", name, strerror(errno));
        free(buf); return -1;
    }
    dm_hdr(buf, 8192, name, 8192);
    d->target_count = 1;
    struct dm_target_spec *spec = (struct dm_target_spec *)(buf + sizeof(struct dm_ioctl));
    spec->sector_start = 0;
    spec->length = sectors;
    spec->status = 0;
    strncpy(spec->target_type, "linear", DM_MAX_TYPE_NAME - 1);
    char *params = (char *)(spec + 1);
    int plen = snprintf(params, 4096, "%s %llu", dev, (unsigned long long)start_sector);
    if (plen <= 0) { free(buf); return -1; }
    size_t used = sizeof(struct dm_ioctl) + sizeof(struct dm_target_spec) + (size_t)plen + 1;
    size_t aligned = (used + 7) & ~(size_t)7;
    spec->next = (uint32_t)((sizeof(struct dm_target_spec) + (size_t)plen + 1 + 7) & ~(size_t)7);
    dm_hdr(buf, 8192, name, (uint32_t)aligned);
    d->target_count = 1;
    /* dm_hdr zeroed buffer; rebuild spec/params after header init */
    spec = (struct dm_target_spec *)(buf + sizeof(struct dm_ioctl));
    spec->sector_start = 0;
    spec->length = sectors;
    spec->status = 0;
    strncpy(spec->target_type, "linear", DM_MAX_TYPE_NAME - 1);
    params = (char *)(spec + 1);
    snprintf(params, 4096, "%s %llu", dev, (unsigned long long)start_sector);
    spec->next = (uint32_t)((sizeof(struct dm_target_spec) + (size_t)plen + 1 + 7) & ~(size_t)7);
    if (ioctl(cfd, DM_TABLE_LOAD, d) < 0) {
        logmsg("N3DM: DM_TABLE_LOAD %s failed: %s", name, strerror(errno));
        dm_hdr(buf, 8192, name, sizeof(struct dm_ioctl));
        d->flags = 0;
        ioctl(cfd, DM_DEV_REMOVE, d);
        free(buf); return -1;
    }
    dm_hdr(buf, 8192, name, sizeof(struct dm_ioctl));
    d->flags = 0;
    if (ioctl(cfd, DM_DEV_SUSPEND, d) < 0) {
        logmsg("N3DM: DM_DEV_SUSPEND %s failed: %s", name, strerror(errno));
        dm_hdr(buf, 8192, name, sizeof(struct dm_ioctl));
        ioctl(cfd, DM_DEV_REMOVE, d);
        free(buf); return -1;
    }
    logmsg("N3DM: created %s sectors=%llu start=%llu dev=%s", name,
           (unsigned long long)sectors, (unsigned long long)start_sector, dev);
    free(buf);
    return 0;
}

int main(int argc, char **argv) {
    logfd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (argc != 4) {
        logmsg("N3DM: usage: n3dm <root_blockdev> <factory_raw_src> <cali_raw1_src>");
        return 2;
    }
    const char *dev = argv[1];
    int bfd = open(dev, O_RDWR | O_CLOEXEC);
    if (bfd < 0) {
        logmsg("N3DM: open %s failed: %s", dev, strerror(errno));
        return 1;
    }
    if (seed_from_file(bfd, (off_t)FACTORY_OFF, FACTORY_LEN, argv[2], "factory_raw") != 0 ||
        seed_from_file(bfd, (off_t)CALI_OFF, CALI_LEN, argv[3], "cali_raw1") != 0) {
        close(bfd);
        return 1;
    }
    fsync(bfd);
    close(bfd);
    sync();
    int cfd = open_control();
    if (cfd < 0) return 1;
    int r = 0;
    if (create_linear(cfd, "factory_raw", dev, FACTORY_SECTOR, FACTORY_LEN / 512) != 0) r = 1;
    if (create_linear(cfd, "cali_raw1", dev, CALI_SECTOR, CALI_LEN / 512) != 0) r = 1;
    close(cfd);
    logmsg("N3DM: done r=%d", r);
    return r;
}
