/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
.section .text.sd_optee_drain, "ax"
.balign 4
.global sd_optee_drain
.global sd_optee_tail_enable

// Drain any stale SHM cache entries left in OP-TEE by the previous Linux
// kernel across kexec without dereferencing stale Normal World struct tee_shm *
// pointers, then tail-call optee_enable_shm_cache(optee).
//
// Entry: x0 = struct optee *optee (optee->invoke_fn at [x0, #0x10])
sd_optee_drain:
    sub sp, sp, #0x60
    stp x29, x30, [sp, #0x10]
    add x29, sp, #0x10
    stp x19, x20, [sp, #0x20]
    str x21, [sp, #0x30]

    mov x19, x0                     // x19 = optee
    ldr x20, [x19, #0x10]           // x20 = optee->invoke_fn
    cbz x20, .Ldone
    mov w21, #128                   // safety bound on cached SHM entries

.Ldrain_loop:
    add x8, sp, #0x40               // &res (struct arm_smccc_res, 32 bytes)
    stp xzr, xzr, [x8]
    stp xzr, xzr, [x8, #0x10]
    str x8, [sp]                    // 9th arg (&res) on stack for optee_smccc_smc
    mov w0, #0x000a                 // OPTEE_SMC_DISABLE_SHM_CACHE (0xb200000a)
    movk w0, #0xb200, lsl #16
    mov x1, xzr
    mov x2, xzr
    mov x3, xzr
    mov x4, xzr
    mov x5, xzr
    mov x6, xzr
    mov x7, xzr
    blr x20
    ldr x0, [sp, #0x40]             // res.a0
    cbnz x0, .Ldone                 // ENOTAVAIL (7) or error -> stop draining
    subs w21, w21, #1
    b.ne .Ldrain_loop

.Ldone:
    mov x0, x19                     // restore x0 = optee
    ldr x21, [sp, #0x30]
    ldp x19, x20, [sp, #0x20]
    ldp x29, x30, [sp, #0x10]
    add sp, sp, #0x60
sd_optee_tail_enable:
    .word 0                         // patched to: b optee_enable_shm_cache
