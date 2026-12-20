/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
/* Mask inherited GICv3 Group 1 interrupt delivery after MMU enable until init_IRQ(). */
.section .text.entry_gic_mask,"ax",%progbits
.global entry_gic_mask
entry_gic_mask:
    mrs x4, nzcv
    mrs x9, CurrentEL
    cmp x9, #4
    b.ne .Ldone
    mrs x10, id_aa64pfr0_el1
    ubfx x10, x10, #24, #4
    cbz x10, .Ldone
    cmp x10, #15
    b.eq .Ldone
    mrs x10, ICC_SRE_EL1
    tbz x10, #0, .Ldone
    msr ICC_IGRPEN1_EL1, xzr
    isb
.Ldone:
    msr nzcv, x4
.global entry_gic_continue
entry_gic_continue:
    .inst 0     /* Patched to: b __primary_switched */
