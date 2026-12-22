/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 LAP87 (OpenDJI PR #92, https://github.com/LAP87/OpenDJI).
 * Adapted for ODJI SD Builder's optional N3 runtime SELinux helper.
 */
/*
 * n3_selinux_mod: a kernel module that writes ENFORCE_VAL to
 * /sys/fs/selinux/enforce and then refuses to load.
 *
 * The write uses the kernel's normal file path with kernel credentials, the same
 * as "echo 0 > /sys/fs/selinux/enforce" from a fully privileged process. init
 * returns an error on purpose, so the module is never left loaded. The mode lives
 * in RAM, so a reboot restores the boot-time setting. Both builds load under the
 * kernel name n3_selinux_mod.
 *
 * It builds without kernel headers. The loader only needs a struct module with
 * the name and the init/exit pointers at the offsets this kernel expects, so that
 * struct is declared here as a sized blob. The offsets below are for the N3
 * kernel 5.4.123-rt59 (arm64).
 *
 * Build macros: ENFORCE_VAL ("0" permissive, "1" enforcing) and VERMAGIC.
 * See n3_selinux_build.sh.
 */
#ifndef ENFORCE_VAL
#error define ENFORCE_VAL as "0" (permissive) or "1" (enforcing)
#endif
#ifndef VERMAGIC
#error define VERMAGIC as the target kernel's vermagic string
#endif

typedef unsigned long size_t;
typedef long ssize_t;
typedef long long loff_t;
struct file;
struct cred;

extern struct cred *prepare_kernel_cred(void *daemon);
extern const struct cred *override_creds(const struct cred *new);
extern void revert_creds(const struct cred *old);
extern struct file *filp_open(const char *filename, int flags, unsigned short mode);
extern int filp_close(struct file *filp, void *id);
extern ssize_t kernel_write(struct file *file, const void *buf, size_t count, loff_t *pos);

#define O_WRONLY 01
#define ECANCELED 125
#define IS_ERR_PTR(p) ((unsigned long)(p) >= (unsigned long)-4095)

/* struct module layout on the N3 kernel. */
#define MODULE_SIZE 0x380
#define MODULE_NAME_OFF 0x18
#define MODULE_INIT_OFF 0x188
#define MODULE_EXIT_OFF 0x330

static int n3_init(void) {
	struct cred *kc = prepare_kernel_cred(0);
	if (!kc)
		return -ECANCELED;

	const struct cred *old = override_creds(kc);
	struct file *f = filp_open("/sys/fs/selinux/enforce", O_WRONLY, 0);
	if (!IS_ERR_PTR(f)) {
		loff_t pos = 0;
		kernel_write(f, ENFORCE_VAL, 1, &pos);
		filp_close(f, 0);
	}
	revert_creds(old);
	return -ECANCELED;
}

static void n3_exit(void) {}

struct module_blob {
	char pad0[MODULE_NAME_OFF];
	char name[MODULE_INIT_OFF - MODULE_NAME_OFF];
	int (*init)(void);
	char pad1[MODULE_EXIT_OFF - MODULE_INIT_OFF - sizeof(void *)];
	void (*exit)(void);
	char pad2[MODULE_SIZE - MODULE_EXIT_OFF - sizeof(void *)];
} __attribute__((aligned(64)));

_Static_assert(sizeof(struct module_blob) == MODULE_SIZE, "struct module size");
_Static_assert(__builtin_offsetof(struct module_blob, init) == MODULE_INIT_OFF, "init offset");
_Static_assert(__builtin_offsetof(struct module_blob, exit) == MODULE_EXIT_OFF, "exit offset");

__attribute__((section(".gnu.linkonce.this_module"), used))
struct module_blob __this_module = {
	.name = "n3_selinux_mod",
	.init = n3_init,
	.exit = n3_exit,
};

/*
 * Module info the kernel reads at load time.
 *
 * import_ns: required to call kernel_write.
 * license: MIT. A non-GPL license only marks the kernel tainted until reboot.
 */
__attribute__((section(".modinfo"), used, aligned(1)))
static const char modinfo[] =
	"license=MIT\0"
	"name=n3_selinux_mod\0"
	"depends=\0"
	"import_ns=VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver\0"
	"vermagic=" VERMAGIC;

/* The arm64 module loader rejects a module without these sections. */
__asm__(".section .plt,\"aw\",@nobits\n.zero 1\n"
	".section .init.plt,\"aw\",@nobits\n.zero 1\n"
	".section .text.ftrace_trampoline,\"aw\",@nobits\n.zero 1\n"
	".text\n");
