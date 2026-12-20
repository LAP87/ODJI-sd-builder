/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
.section .text.sd_camera_guard, "ax", %progbits
.balign 8
.global sd_camera_guard
.global vtx_continue
.global vtx_unavailable
.global mctf_context_delta
.global sd_camera_release
.global vtx_release

sd_camera_guard:
    cbz x19, missing
    adr x9, .Lmctf_context_delta
    ldr x10, [x9]
    ldr x9, [x9, x10]
    cbz x9, missing
vtx_continue:
    .inst 0

missing:
    mov x19, xzr
vtx_unavailable:
    .inst 0

.balign 8
mctf_context_delta:
.Lmctf_context_delta:
    .quad 0

sd_camera_release:
    cbz x0, .Lno_handle
vtx_release:
    .inst 0
.Lno_handle:
    ret
