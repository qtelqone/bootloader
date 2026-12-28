# Q-Tel Q1 bootloader unlock and relock

This repository contains the Python helper script, upstream `mtkclient` patch, unit tests, and verification dumps for unlocking and relocking the Q-Tel Q1 (`k37m_m01c` / MediaTek `MT6737M`) bootloader completely over USB.

## why standard fastboot flashing unlock fails

1. Inspecting `lk_a.bin` shows that `fastboot flashing unlock` displays a confirmation prompt requiring volume up to accept:
   ```text
   Yes (Volume UP):Unlock(may void warranty).
   No (Volume Down):Do not unlock bootloader.
   ```
2. Checking `/dev/input/event*` (`getevent -pl`) reveals that the Q1 physical T9 keypad (`mtk-kpd`) has no volume up or volume down keys. Volume keys only exist on `ACCDET`, the 3.5 mm headset jack.

## hardware and bootloader analysis

Capturing `MT65xx Preloader` (`0e8d:2000`, which enumerates for roughly 2.8 seconds on every reboot) with `mtkclient` revealed:

- SoC: `MT6737M/MT6735G` (`hwcode = 0x335`, `hw_ver = 0xcb00`, `sej_base = 0x10008000`)
- Hardware security: `SBC=False`, `SLA=False`, `DAA=False` (unprotected Preloader and DA)
- `seccfg` partition: factory-blank (all `0x00` bytes across 512 KB)
- `lk_a.bin` analysis:
  - Load address: `0x41e00000` (after 512-byte MTK header)
  - Uses SecCfgV3 (`AND_SECCFG_v` string at offset `0x5db34`) with hardware SEJ/HACC encryption (`SECCFG_HWTYPE=V2` -> `sej_sec_cfg_hw`)
  - Embedded AVB 2.0 RSA-2048 public key modulus (256 raw big-endian bytes) located at offset `0x6721c`..`0x6731c`

## upstream mtkclient bugs fixed

`unlock_q1_bootloader.py patch` (and `seccfg_mtkclient.patch`) fixes four upstream bugs in `mtkclient` v2.1.4:

1. `mtkclient/Library/Hardware/seccfg.py` (`SecCfgV3.__init__`): `self.hwtype` defaults to `None` instead of `"V2"` (SEJ/HACC V3), crashing when initializing a factory-blank `seccfg`.
2. `mtkclient/Library/Hardware/seccfg.py` (`SecCfgV3.__init__`): `self.imginfo` is initialized as flat `b"\x00" * (0x68 * 20)` instead of `[b"\x00" * 0x68 for _ in range(20)]`, breaking iteration in `SecCfgV3.create()`.
3. `mtkclient/Library/DA/legacy/dalegacy_lib.py` (`finish`): reads `ack = self.usbread(1)[0]` (an `int`) and compares `if ack is self.Rsp.ACK:` (a `bytes` object `b"\x5A"`), which is always `False`, leaving Legacy DA hanging after `FINISH_CMD` (`0xD9`).
4. `mtkclient/Library/DA/mtk_da_handler.py` (`da poke`): reads `args.filename` unconditionally even though the CLI parser does not define it, raising `AttributeError` on `mtk da poke`.

In addition, `unlock_q1_bootloader.py wdt-reboot` bypasses `mtk reset` by writing `0x00001209` to the MT6737M hardware watchdog reset register (`WDT_SWRST` at `0x10212014`) over Legacy DA `WRITE_REG32` (`0x7B`), triggering an immediate clean reboot over USB with no PMIC latch or battery pull.

## repository layout

- `unlock_q1_bootloader.py`: CLI tool to patch `mtkclient`, inspect `lk_a.bin`, back up partitions, unlock via SecCfgV3, relock to factory `seccfg`, and trigger `wdt-reboot`.
- `seccfg_mtkclient.patch`: unified diff of the `mtkclient` fixes (`seccfg.py`, `dalegacy_lib.py`, `mtk_da_handler.py`).
- `tests/test_unlock_cli.py`: standard library `unittest` suite covering CLI help output, patch syntax, `patch` logic, and `inspect-lk`.
- `docs/dumps/device_info.txt`: pre-unlock ADB device summary dump.
- `docs/dumps/all_props.txt`: pre-unlock `getprop` dump.
- `docs/dumps/fastboot_getvar.txt`: `fastboot getvar all` output in locked state.
- `docs/dumps/mtk_unlock_v3_V2.log`: log of successful SecCfgV3 hardware-encrypted unlock (`0x1A00/0x1A00`).
- `docs/dumps/fastboot_unlocked_verify.txt`: post-unlock fastboot verification (`unlocked: yes`, `secure: no`).

## downloading release bundles

Pre-packaged release archives (`qtelqone-bootloader-<version>.tar.gz`) and `SHA256SUMS.txt` are published on the [releases page](https://github.com/qtelqone/bootloader/releases).

```bash
curl -LO https://github.com/qtelqone/bootloader/releases/latest/download/SHA256SUMS.txt
# Replace <version> with the release tag (for example v1.0.0)
curl -LO https://github.com/qtelqone/bootloader/releases/download/<version>/qtelqone-bootloader-<version>.tar.gz
sha256sum -c SHA256SUMS.txt
tar -xzf qtelqone-bootloader-<version>.tar.gz
```

Each archive contains `unlock_q1_bootloader.py`, `seccfg_mtkclient.patch`, `README.md`, and an internal `SHA256SUMS.txt`.

## unlock procedure

### 1. install mtkclient and apply the patch

```bash
sudo apt-get install -y adb fastboot python3-venv python3-dev libusb-1.0-0-dev
git clone --depth 1 https://github.com/bkerler/mtkclient.git
cd mtkclient && python3 -m venv venv && ./venv/bin/pip install -r requirements.txt .
cd ..

# Patch mtkclient in the venv
python3 unlock_q1_bootloader.py patch --mtk-venv ./mtkclient/venv
```

### 2. inspect lk_a.bin (optional)

Obtain `lk_a.bin` and `vbmeta_a.bin` from your own backup or from [qtelqone/stock](https://github.com/qtelqone/stock), then run:

```bash
python3 unlock_q1_bootloader.py inspect-lk --lk ./lk_a.bin --vbmeta ./vbmeta_a.bin
```

### 3. back up critical partitions

```bash
python3 unlock_q1_bootloader.py backup --mtk ./mtkclient/venv/bin/mtk --out ./backup
```

Reboot the device via `adb reboot` or `fastboot reboot` (or reinsert the battery and plug in USB) while `mtkclient` is listening for `0e8d:2000`.

### 4. unlock the bootloader and reboot via wdt-reboot

```bash
python3 unlock_q1_bootloader.py unlock --mtk ./mtkclient/venv/bin/mtk --hwtype V2

# Clean hardware watchdog reboot (no PMIC latch, no battery pull required)
python3 unlock_q1_bootloader.py wdt-reboot --mtk-venv ./mtkclient/venv
```

Standard `mtk reset` sends `FINISH_CMD` (`0xD9`), which hits the upstream `dalegacy_lib.py:finish()` bug and leaves the PMIC latched until a battery pull. `wdt-reboot` writes `0x00001209` to `MT6737M WDT_SWRST` (`0x10212014`) over Legacy DA `WRITE_REG32` (`0x7B`) to trigger an immediate clean reboot over USB.

### 5. verify unlocked state

- In Android (`adb shell getprop`):
  - `ro.boot.flash.locked`: `0`
  - `ro.boot.vbmeta.device_state`: `unlocked`
  - `ro.boot.verifiedbootstate`: `orange`
- In fastboot (`adb reboot bootloader`):
  - `fastboot getvar unlocked` -> `yes`
  - `fastboot getvar secure` -> `no`

## relocking the bootloader

### option 1: factory relock with original OEM key

Restore all 5 factory-signed stock images (`stock_system_a.img`, `stock_product_a.img`, `stock_vendor_a.img`, `boot_a.bin`, `vbmeta_a.bin`) as documented in [qtelqone/stock](https://github.com/qtelqone/stock), wipe `userdata` and `metadata`, and then restore the factory-blank `seccfg.bin`:

```bash
python3 unlock_q1_bootloader.py relock-factory --mtk ./mtkclient/venv/bin/mtk --seccfg ./backup/seccfg.bin
python3 unlock_q1_bootloader.py wdt-reboot --mtk-venv ./mtkclient/venv
```

### option 2: self-signed relock with custom AVB key

Because `SBC=False` (Preloader does not verify `lk_a`'s signature) and the 256-byte RSA-2048 modulus used by `lk_a` to validate `vbmeta_a` sits at offset `0x6721c` of `lk_a.bin`, you can replace those 256 bytes with your own RSA-2048 public key modulus, sign custom `vbmeta_a`, `boot_a`, `system_a`, and `vendor_a` images with `avbtool`, and relock `seccfg` for a `green` verified boot state on custom firmware. Always keep a backup of stock `lk_a.bin` before modifying it.

## related repositories

- [qtelqone/stock](https://github.com/qtelqone/stock): stock firmware dumps and restore instructions
- [qtelqone/recovery](https://github.com/qtelqone/recovery): custom recovery (TWRP) port
- [qtelqone/lineage](https://github.com/qtelqone/lineage): LineageOS device tree and build setup
- [qtelqone/kernel](https://github.com/qtelqone/kernel): MT6737M kernel source and configuration
