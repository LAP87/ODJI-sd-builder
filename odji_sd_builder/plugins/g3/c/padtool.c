/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
/* g3_padtool — on-device pad staging for g3_initcap v4 rm-pad (root-only).
 *
 *   g3_padtool frag  <root> <rounds> <mb>   pwrite 4K zero chunks at strided
 *                                           offsets per file + sparse tail at
 *                                           mb (fragment eviction: rm cost up)
 *   g3_padtool xattr <root> <kb>            setxattr user.g3pad <kb> per file
 *   g3_padtool link  <root> <n> [base]      add n hardlinks h<i> to base file
 *                                           per directory (entries without
 *                                           inodes — bypasses the ext4 inode
 *                                           pool cap; default base = first
 *                                           regular file found per dir)
 *
 * One process, syscall-cheap: replaces the 100k-fork dd/setfattr shell loops.
 * Static aarch64-musl build; no deps. Deterministic stride (997*k + d*37 + f*13)
 * matches rm_pad_calibrate.sh's dd pattern so results stay comparable.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/xattr.h>

typedef void (*op_fn)(const char *path, int d, int f, void *arg);

static struct stat st;

static int walk(const char *root, op_fn op, void *arg)
{
    DIR *dp = opendir(root);
    if (!dp) { perror(root); return -1; }
    struct dirent *de;
    int nfiles = 0, d = 0;
    char path[4096];
    while ((de = readdir(dp))) {
        if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
        snprintf(path, sizeof path, "%s/%s", root, de->d_name);
        if (lstat(path, &st) == 0 && S_ISDIR(st.st_mode)) {
            nfiles += walk(path, op, arg);
            d++;
        } else if (lstat(path, &st) == 0 && S_ISREG(st.st_mode)) {
            op(path, d, nfiles, arg);
            nfiles++;
        }
    }
    closedir(dp);
    return nfiles;
}

struct frag_arg { int rounds; off_t tail; };

static void op_frag(const char *path, int d, int f, void *v)
{
    struct frag_arg *a = v;
    int fd = open(path, O_WRONLY);
    if (fd < 0) return;
    char blk[4096];
    memset(blk, 0, sizeof blk);
    for (int k = 1; k <= a->rounds; k++) {
        off_t off = (off_t)(997LL * k + d * 37 + f * 13) * 4096;
        if (pwrite(fd, blk, sizeof blk, off) < 0) break;
    }
    if (a->tail) ftruncate(fd, a->tail);   /* sparse tail beyond last extent */
    close(fd);
}

struct xattr_arg { size_t kb; char *val; };

static void op_xattr(const char *path, int d, int f, void *v)
{
    (void)d;
    (void)f;
    struct xattr_arg *a = v;
    setxattr(path, "user.g3pad", a->val, a->kb, 0);
}

/* link mode: snapshot dirs first (adding entries during readdir would feed
 * readdir its own creations), then hardlink n entries per dir to its f0. */
#define MAXDIRS 2048
static char g_dirs[MAXDIRS][4096];
static int g_ndirs;

static void collect_dirs(const char *root)
{
    if (g_ndirs >= MAXDIRS) return;
    DIR *dp = opendir(root);
    if (!dp) return;
    struct dirent *de;
    char path[4096];
    snprintf(g_dirs[g_ndirs++], sizeof g_dirs[0], "%s", root);
    while ((de = readdir(dp))) {
        if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
        snprintf(path, sizeof path, "%s/%s", root, de->d_name);
        if (lstat(path, &st) == 0 && S_ISDIR(st.st_mode)) collect_dirs(path);
    }
    closedir(dp);
}

static int do_link(const char *root, int n)
{
    collect_dirs(root);
    long total = 0;
    for (int i = 0; i < g_ndirs; i++) {
        char base[4200];
        snprintf(base, sizeof base, "%s/f0", g_dirs[i]);   /* pad tar names files f0.. */
        struct stat b;
        if (stat(base, &b) != 0) continue;
        for (int k = 0; k < n; k++) {
            char lnk[4300];
            snprintf(lnk, sizeof lnk, "%s/h%d", g_dirs[i], k);
            if (link(base, lnk) == 0) total++;
        }
    }
    printf("link %s n_per_dir=%d dirs=%d links=%ld\n", root, n, g_ndirs, total);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: %s frag <root> <rounds> <mb> | xattr <root> <kb> | link <root> <n>\n", argv[0]);
        return 2;
    }
    if (!strcmp(argv[1], "link")) {
        if (argc < 4) return 2;
        return do_link(argv[2], atoi(argv[3]));
    } else if (!strcmp(argv[1], "frag")) {
        if (argc < 5) return 2;
        struct frag_arg a = { atoi(argv[3]), (off_t)atol(argv[4]) * 1024 * 1024 };
        printf("frag %s rounds=%d tail_mb=%lld files=%d\n", argv[2], a.rounds,
               (long long)a.tail / (1024 * 1024), walk(argv[2], op_frag, &a));
    } else if (!strcmp(argv[1], "xattr")) {
        if (argc < 4) return 2;
        struct xattr_arg a = { (size_t)atoi(argv[3]) * 1024, 0 };
        a.val = malloc(a.kb ? a.kb : 1);
        memset(a.val, 'a', a.kb);
        printf("xattr %s kb=%zu files=%d\n", argv[2], a.kb / 1024,
               walk(argv[2], op_xattr, &a));
    } else return 2;
    return 0;
}
