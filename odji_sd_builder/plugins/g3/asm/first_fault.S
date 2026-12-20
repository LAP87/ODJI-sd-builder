/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
.section .text.first_fault, "ax", %progbits
.balign 8

.macro hook name, kind, frame
.global \name\()_entry, \name\()_resume
\name\()_entry:
    adr x17, .L\name\()_resume
    mov w16, #\kind
    b .Lrecord
.L\name\()_resume:
    stp x29, x30, [sp, #-\frame]!
\name\()_resume:
    .inst 0
.endm

hook panic, 1, 224
hook fault, 2, 192
hook serror, 3, 192
hook die, 4, 208

// All entry points preserve the function's input registers, LR and stack.
.Lrecord:
    adr x9, .Lanchor
    ldr x11, .Lstate_delta
    ldr w11, [x9, x11]
    cbz w11, .Lreturn             // The linear map is ready by rest_init.
    ldr x11, .Lphysvirt_delta
    ldr x11, [x9, x11]
    cbz x11, .Lreturn
    ldr x9, .Lphysical_slot
    sub x9, x9, x11               // Linux arm64 __phys_to_virt().

    cmp w16, #1
    b.eq .Lclaim
    cmp w16, #2
    csel x15, x3, x1, eq         // die_kernel_fault regs, or die regs.
    cmp w16, #3
    csel x15, x0, x15, eq        // arm64_serror_panic regs.
    cbz x15, .Lreturn

.Lclaim:
    ldr x10, .Ltoken
.Lretry:
    ldaxr x11, [x9]
    cmp x11, x10
    b.eq .Lalready_claimed
    stlxr w12, x10, [x9]
    cbnz w12, .Lretry

    mov w13, #0x3347             // G3FF, version 1, and the entry kind.
    movk w13, #0x4646, lsl #16
    movk x13, #1, lsl #32
    orr x13, x13, x16, lsl #48
    mrs x14, mpidr_el1
    stp x13, x14, [x9, #8]
    mov x11, x30
    mov x12, xzr
    mov x13, xzr
    mov x14, xzr
    cmp w16, #1
    b.eq .Lstore                 // Direct panic: PC is the caller, no pt_regs.
    ldr x11, [x15, #0x100]
    ldr x12, [x15, #0xf0]
    ldr x15, [x15, #0x108]
    cmp w16, #3
    b.eq .Lserror
    mov w13, w2                  // ESR for kernel fault, err for die().
    cmp w16, #2
    csel x14, x1, xzr, eq        // FAR is valid for die_kernel_fault only.
    b .Lstore_regs
.Lserror:
    mov x13, x1
.Lstore_regs:
    str x15, [x9, #56]
    b .Lstore_common
.Lstore:
    str xzr, [x9, #56]
.Lstore_common:
    stp x11, x12, [x9, #24]
    stp x13, x14, [x9, #40]
    mrs x11, ctr_el0
    ubfx x11, x11, #16, #4       // DminLine in log2(words).
    mov x12, #4
    lsl x12, x12, x11
    mov x13, x9
    add x14, x9, #64
.Lclean:
    dc cvac, x13
    add x13, x13, x12
    cmp x13, x14
    b.lo .Lclean
    dsb sy
    str x10, [x14]               // Commit last, with the same attempt token.
    dc cvac, x14
    dsb sy
.Lreturn:
    br x17
.Lalready_claimed:
    clrex
    b .Lreturn

.balign 8
.Lanchor:
.global fault_anchor, fault_state_delta, fault_physvirt_delta, fault_physical, fault_token
fault_anchor:
.Lstate_delta:
fault_state_delta: .quad 0
.Lphysvirt_delta:
fault_physvirt_delta: .quad 0
.Lphysical_slot:
fault_physical: .quad 0
.Ltoken:
fault_token: .quad 0
