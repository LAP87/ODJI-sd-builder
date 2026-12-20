/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
 * See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
 */
#define NTLOG_PREFIX "sd_boot"
#include "natartos_common.h"

#define REQUEST "/system/bin/sh /vendor/natartos/sd-boot/request.sh "

int natartos_mod_register(void *(*lookup)(void *, const char *)) {
    natartos_menu_register_fn reg =
        (natartos_menu_register_fn)lookup((void *)0, "natartos_menu_register");
    if (!reg) return 0;

    const natartos_menu_entry prepare = {
        .id = "g3_sd_prepare",
        .name = "Arm SD OS boot",
        .subtitle = "Then select Boot SD OS within 30 seconds",
        .command = REQUEST "arm",
        .priority = 480,
    };
    const natartos_menu_entry boot = {
        .id = "g3_sd_boot",
        .name = "Boot SD OS",
        .subtitle = "Arm first. The display will go dark during boot.",
        .command = REQUEST "boot",
        .priority = 481,
    };
    if (reg(&prepare) < 0 || reg(&boot) < 0) return -1;
    return 0;
}
