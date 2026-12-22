/*
 * Pioneer CDJ-2000 MAIN board -- hardware that fails at power-on.
 *
 * Every switch is off by default; unset, no call here changes anything.
 * RUNNING.md, "Hardware that fails at power-on", describes them.
 *
 * Copyright (C) 2026 RaftTone
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_SH4_CDJ2000_FAULTS_H
#define HW_SH4_CDJ2000_FAULTS_H

#include "exec/hwaddr.h"

/* Reads the environment; a switch it cannot parse stops the board. */
void cdj_faults_init(MemoryRegion *system, bool nxs);

/* CDJ_USB_STOP_HELD_S: the USB STOP line is still held low. */
bool cdj_fault_usb_stop_held(void);
/* CDJ_DSP_HINT_BUSY_S, or a DSP that is down: HINT reads high. */
bool cdj_fault_hint_high(void);
/* A DMA into the HPI is about to run; true = it sticks and never ends. */
bool cdj_fault_hpi_dma(const uint32_t *chcr, hwaddr destination);
/* A port register of the SoC block is written. */
void cdj_fault_port_write(hwaddr address, uint16_t old, uint16_t value);
/* The bus controller's wait register of area 3 is written. */
void cdj_fault_cs3wcr(uint32_t value);

#define CDJ_CS3WCR 0xff80203c

#endif
