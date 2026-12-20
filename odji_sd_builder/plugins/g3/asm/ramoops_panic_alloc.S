/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
/* Allocate one native dmesg zone after the vendor console zones. */
.section .text.ramoops_panic_alloc, "ax", %progbits
.balign 4
.global ramoops_allocate_call
.global ramoops_resume_probe

    ldr x5, [x20, #0x40]  // cxt->record_size
    cbz x5, .Lresume
    stp xzr, x30, [sp, #-16]!  // flags argument and caller LR
    adr x0, .Lname
    mov x1, x23           // dev
    mov x2, x20           // &cxt->dprzs
    mov x3, x24           // &paddr, after the stock console zones
    mov x4, x5            // reserve exactly one record
    add x6, x20, #0x80    // &cxt->max_dump_cnt
    mov w7, wzr           // native dmesg zone signature
ramoops_allocate_call:
    .inst 0               // bl ramoops_init_przs
    ldp xzr, x30, [sp], #16
.Lresume:
    ldr w1, [x20, #0x80]  // original max_dump_cnt load before pstore registration
ramoops_resume_probe:
    .inst 0               // b ramoops_probe + 0x4bc
.Lname:
    .asciz "dmesg"
.balign 4

.global ramoops_early_dump
.global ramoops_dump_call
.global ramoops_save_panic_resume
ramoops_early_dump:
    stp x0, x1, [sp, #-32]!  // preserve save_panic_info arguments
    str x30, [sp, #16]
    mov w0, #1              // KMSG_DUMP_PANIC
ramoops_dump_call:
    .inst 0                 // bl kmsg_dump
    ldr x30, [sp, #16]
    ldp x0, x1, [sp], #32
ramoops_save_panic_resume:
    .inst 0                 // b save_panic_info
