# Emotiv-LSL Documentation

# Emotiv-LSL
## Description
LSL (Lab Streaming Layer) server for the Emotiv EPOC X headset, based on the original [CyKit] and [emotiv] (https://github.com/vtr0n/emotiv-lsl) project. This project allows acquiring, reading, and exporting raw data from the headset.

### Epoc X decode notes (2.4 GHz USB HID-first)
- **Transport**: 2.4 GHz USB HID (`0x1234:0xED02` and `0x21A1:0x0001`, composite `MI_01`). Queries Feature Report `0x00` on open for `dongle_fw`, `headset_fw`, paired `headset_serial` (`EPOCX-<HEX>`), `eeg_rate` (`128/256 Hz`), `eeg_bits` (`14/16`), and `mems_rate` (`0/32/64/128 Hz`, default `32 Hz`). Optional 33-byte Output Report `0x00` reconfigures rates (`--eeg-rate`, `--eeg-bits`, `--mems-rate`).
- **Crypto**: Supports both Version 2 (`fw <= 0x073E`, `"UD..."` dongle reverse, `XOR 0x55`, AES-128-ECB) and Version 4 (`fw >= 0x073F`, paired `headset_serial[:8]` SHA-256 schedule, `XOR 0x14`, AES-256-ECB).
- **Packet demux & continuous CQ**: Every 32-byte USB HID input report is decrypted and demuxed on `plain[1] & 0x7F`: `0x10` -> Mode-7 EEG (`14` ch uV + continuous threshold-aligned per-electrode CQ score `0->0, 0.2->1, 0.7->2, 1.7->3, >1.7->3+(norm-1.7)` + `counter == eeg_rate - 1` battery latch + `marker_hw`), `0x20` -> 20-byte Motion (`Q0..Q3`, `AccX..Z`, `MagX..Z`, `--headband-position {top,back}`). Motion LSL is enabled by default (`--no-motion` to disable).
- **Historical XDF comparability**: `python scripts/recover_legacy_xdf_cq.py <recording.xdf> [-o out.csv]` (and `emotiv_lsl.legacy_xdf_cq.reconstruct_legacy_equality_array`) losslessly reconstructs continuous 14-channel CQ scores and battery `%` from older nibble-scraped `.xdf` files.
- Offline checks: `python -m tests.test_epoc_x_decode`, `python -m tests.test_epocx_wire`, `python -m tests.test_legacy_xdf_cq`, `python -m tests.test_flutter_raw_csv`, `python -m tests.test_client_compat`, `python -m tests.test_client_compat_flutter`, and `python -m tests.test_client_compat_inventory`

### Flutter session `raw.csv` → offline decode / wire replay

The Flutter logger always writes undecrypted BLE payloads to `raw.csv` (plus `btKeyHex` / `serialSource` in `session.json`). Re-decode after transfer:

```bash
python scripts/decode_flutter_raw_csv.py /path/to/session_2025-…
# writes eeg_offline.csv + motion_offline.csv in that folder

python scripts/decode_flutter_raw_csv.py /path/to/session_2025-… \
  -o /path/to/session_2025-…/replay.epocxwire
python main.py --replay /path/to/session_2025-…/replay.epocxwire --replay-speed 0
```

Payload length classifies EEG (multiples of 32) vs motion (multiples of 20); the CSV `kind` column is advisory only.

### Exact HID session capture + replay (headset emulator)

Record **every** HID read outcome (REPORT payloads of any size, EMPTY timeouts, ERROR, OPEN/CLOSE) plus device metadata into `.epocxwire` v2, then replay through decrypt → decode → LSL without the dongle:

```bash
# Live capture (exact bytes + gaps)
python main.py --record session.epocxwire

# Replay the capture (EMPTY gaps exercise disconnect-timeout logic)
python main.py --replay session.epocxwire
python main.py --replay session.epocxwire --replay-speed 0   # as fast as possible
```

XDF → wire is a **synthetic** path (re-encrypts decoded µV); prefer `--record` for regression gold files.

```bash
python scripts/xdf_to_epocx_wire.py recording.xdf -o recording.epocxwire
python main.py --replay recording.epocxwire
# Same dump works with emotiv-lsl-cpp:
#   ./emotiv_lsl --replay recording.epocxwire --replay-speed 0
```

#### Headset-client compatibility suite (Python / C++ / Flutter)

Layered tests under `tests/` treat three clients: Python `emotiv-lsl`, C++ `emotiv-lsl-cpp`, and Flutter `flutter_application_final_emotiv_logger` (via synthetic `raw.csv` + `session.json` → `.epocxwire`). Hard-assert EEG (+ CQ for HID path) sample parity. Flutter-specific LSL/schema gaps (no eQuality, motion type `Accelerometer`, BLE `source_id`) live in `test_client_compat_inventory`. C++ LSL subprocess compare runs only when a binary is found.

```bash
# Always (offline decode + inventory)
python -m tests.test_client_compat
python -m tests.test_client_compat_flutter
python -m tests.test_client_compat_inventory

# With C++ LSL compare (sibling build or explicit path)
EMOTIV_LSL_CPP=../emotiv-lsl-cpp/build/install/emotiv_lsl python -m tests.test_client_compat
EMOTIV_LSL_CPP=../emotiv-lsl-cpp/build/install/emotiv_lsl python -m tests.test_client_compat_flutter

# Manual one-shot CLI (same helpers)
python scripts/compare_py_cpp_replay.py session.epocxwire

# Flutter in-app crypto gate (from sibling Flutter repo)
#   flutter test test/crypto_codec_test.dart
```

#### hidapi shim (old `.exe` / live HID path)

For binaries **without** `--replay` (e.g. `emotiv_lsl_pre-2026-11-11.exe`), use the process-local shim in `tools/hidapi_shim/`: it presents mfg `Emotiv`, usage `2`, VID `0x1234`, and wire-header `serial=` so AES matches the capture, then paces REPORT payloads from `.epocxwire`.

```powershell
# Build shim hidapi.dll (VS / CMake), then:
pixi run python scripts/launch_hid_shim.py session.epocxwire --exe path\to\emotiv_lsl.exe --speed 1
# LabRecorder XDF vs Python reference:
pixi run python scripts/compare_xdfs.py lab.xdf --wire session.epocxwire
```

#### WinUHid feeder (experimental)

WinUHid is **incomplete for Emotiv** (no reliable USB serial → wrong AES key). Prefer the hidapi shim or in-process `--replay`. Dry-run only is still useful:

```bash
python scripts/feed_winuhid.py session.epocxwire --dry-run --speed 0
```

UDECX / USBIP full-USB emulation is deferred unless Device Manager fidelity is required.
---

## Prerequisites
### Dependencies
- **Python 3.8**: Create a dedicated conda environment.
- **Liblsl**: Install the LSL library for Python.
- **Additional packages**: Use `requirements.txt` to install necessary dependencies.

---

## Installation
### Basic Steps

### macOS (Apple Silicon)
```bash
brew install hidapi libusb labstreaminglayer/tap/lsl
# Use a native arm64 shell/uv (not Rosetta) so pylsl links the arm64 Homebrew liblsl
uv python pin 3.12
uv sync
source .venv/bin/activate

# Confirm the USB receiver is visible, then stream:
python scripts/list_emotiv_hid.py
python main.py

# Optional frozen single-file binary (also installs to ~/bin/emotiv_lsl):
python scripts/build_macOS_app.py
./dist/emotiv_lsl
# or: emotiv_lsl   # if ~/bin is on PATH
```

## Install Pixi:
```ps1
powershell -ExecutionPolicy ByPass -c "irm -useb https://pixi.sh/install.ps1 | iex"
pixi global install pixi-pack pixi-unpack

pixi run python main.py
```

1. **Create a conda environment**: 
   ```bash
   conda create -n lsl_env python=3.8
   ```
2. **Activate the environment**:
   ```bash
   conda activate lsl_env
   ```
3. **Install dependencies**:
   ```bash
   conda install -c conda-forge liblsl
   pip install -r requirements.txt
   ```

---

## Usage
1. **Launch the LSL server** (the USB receiver can be plugged in before or after launch):
   ```bash
   python main.py
   ```
   If the Emotiv USB receiver is not plugged in, the app prints that the receiver needs to be plugged in and waits. After the dongle appears, it waits for the headset if needed, then starts streaming. You can also connect the dongle and turn on the headset first; make sure the indicator lights signal an active connection.
2. **Wait for streaming to start**:
   On Windows, the console stays visible while the USB receiver or headset link is still coming up. After the first successful EEG connection (and again if you restore the console and the link comes back), the window hides to the system tray. Left-click the tray icon, or choose **Toggle Console**, to show it again; **Exit** quits. The same tray flashes the icon and taskbar if an established headset EEG link is later lost, plays a system exclamation tone, and shows a self-dismissing balloon (`Headset connection lost`, ~5s). Reconnect clears the flash and balloon. This tray behavior is Windows-only; macOS and Linux keep the console in the foreground.
3. **Visualize the signal**:
   - In the conda environment, install and launch `bsl_stream_viewer`:
     ```bash
     pip install bsl
     bsl_stream_viewer
     ```

---

## Docker
### Installation and Execution
1. **Configure the Docker project**:
   ```bash
   chmod +x ./setup_emotiv_docker.sh
   sudo ./setup_emotiv_docker.sh
   ```
2. **Launch Docker containers**:
   ```bash
   sudo docker-compose build
   sudo docker-compose up
   ```
3. **Alternative with `docker run`**:
   ```bash
   docker run -d \
     --name emotiv \
     --privileged \
     --device /dev/bus/usb:/dev/bus/usb \
     -v $(pwd):/app \
     -e PYTHONUNBUFFERED=1 \
     thefleur075/python_pylsl_emotiv \
     conda run -n lsl_env python main.py
   ```

---

## Usage Examples
### Raw Data Acquisition
1. Launch the LSL server:
   ```bash
   python main.py
   ```
2. Read raw data:
   ```bash
   python examples/read_data.py
   ```

### Data Export with MNE
1. Launch the LSL server:
   ```bash
   python main.py
   ```
2. Export data to a `.fif` file:
   ```bash
   python examples/read_and_export_mne.py
   ```

---

## Roadmap
- **Windows Support**: Currently in development.

---

## Resources
- Original project: [Emotiv-LSL on GitHub](https://github.com/vtr0n/emotiv-lsl)

--- 



## 2025-05-30 - Pho WindowsVM Setup

python main.py
```ps1
(.venv) PS C:\Users\pho\repos\emotiv-lsl> history

  Id CommandLine
  -- -----------
   1 cd .\repos\
   2 ls
   3 pwd
   4 git clone https://github.com/CommanderPho/emotiv-lsl.git
   5 cd .\emotiv-lsl\
   6 ls
   7 code .
pyenv local
pyenv
pyenv exec python -m pip install pipenv
pyenv exec python -m pip install --upgrade pip
pyenv exec python -m pip install venv
pyenv exec python -m venv .venv
.\.venv\Scripts\Activate.ps1
pyenv local .\.venv\Scripts\python.exe
python -m pip install --upgrade pip
python -m pip install pipenv
python -m pipenv install
python -m pip install bsl
  ```


## 2025-06-17 - Actually working on DietPiVMWareEEG.local (via SSH)
```
git clone https://github.com/CommanderPho/emotiv-lsl.git
cd emotiv-lsl/
ls
mamba
deactivate
conda deactivate
ls
mamba create -n lsl_env python=3.8
mamba activate lsl_env
mamba install -c conda-forge liblsl
pip install -r requirements_for_mamba.txt
python main.py
sudo apt update
sudo apt install -y libhidapi-dev libhidapi-hidraw0 libhidapi-libusb0 libusb-1.0-0-dev build-essential libpugixml-dev qt6-base-dev freeglut3-dev
sudo apt update
ls
python main.py

```


## 2025-06-17 - Actually working on EpocXTestingClone (Win10 VM)
```
git clone https://github.com/CommanderPho/emotiv-lsl.git
cd emotiv-lsl/
micromamba create -n lsl_env python=3.8
micromamba activate lsl_env
micromamba install -c conda-forge liblsl
pip install -r requirements_for_mamba.txt
python main.py
ls
python main.py

```

Mamba python env path: `"C:\Users\pho\micromamba\envs\lsl_env\python.exe"`


### Had to install `hidapi-win` manually:
1. Downloaded the latest release from https://github.com/libusb/hidapi/releases
[hidapi-releases](https://github.com/libusb/hidapi/releases/tag/hidapi-0.15.0) and unzippped it in the `emotiv-lsl` folder.
```
hidapi-win
 ┣ include
 ┃ ┣ hidapi.h
 ┃ ┗ hidapi_winapi.h
 ┣ x64
 ┃ ┣ hidapi.dll
 ┃ ┣ hidapi.lib
 ┃ ┗ hidapi.pdb
 ┗ x86
 ┃ ┣ hidapi.dll
 ┃ ┣ hidapi.lib
 ┃ ┗ hidapi.pdb
 ```

```
copy "C:\Users\pho\repos\emotiv-lsl\hidapi-win\x64\hidapi.dll" "C:\Users\pho\micromamba\envs\lsl_env\Library\bin\"
```


## 2025-10-29 - proposed UV .venv equiv

copy "C:\Users\pho\repos\emotiv-lsl\hidapi-win\x64\hidapi.dll" ".venv\Scripts\"

PATH=C:\Users\pho\repos\emotiv-lsl\hidapi-win\x64;%PATH%

```
 hid                        1.0.4               pypi_0                  pypi 
```

```python
(lsl_env) PS C:\Users\pho\repos\EmotivEpoc\emotiv-lsl> python -m pip show hid
Name: hid
Version: 1.0.4
Summary: ctypes bindings for hidapi
Home-page: https://github.com/apmorton/pyhidapi
Author: Austin Morton
Author-email: amorton@juvsoft.com
License: MIT
Location: c:\users\pho\micromamba\envs\lsl_env\lib\site-packages
Requires:
Required-by:
(lsl_env) PS C:\Users\pho\repos\EmotivEpoc\emotiv-lsl> 
```

```ps1
$env:PATH = "$PWD\hidapi-win\x64;" + $env:PATH
uv run python main.py
```



## SUCESS - 2023-06-18 - Got Completely working with my new Emotiv Epoc X via USB reciever.
I discovered that you have to launch several terminals: 
1. first the server: `python main.py`, 
2. then the logger/file writer `examples/pho_read_and_export_mne.py`
3. Optionally, you can also visualize the results with: `bsl_stream_viewer`.



copy "C:\Users\pho\repos\emotiv-lsl\hidapi-win\x64\hidapi.dll" "C:\Users\pho\micromamba\envs\lsl_env\Library\bin\"

copy hidapi-win\x64\hidapi.dll "K:\FastSwap\Environments\micromamba\envs\lsl_env\Library\bin\"

copy hidapi-win\x64\hidapi.dll "C:\Users\pho\micromamba\envs\lsl_env\Library\bin\"

```

# Running

In two separate terminal tabs:
1. Activate the conda environment, launch the server backend
```ps1
micromamba activate lsl_env
python main.py
```

2. Launch the `bsl_stream_viewer`:
   ```ps1
micromamba activate lsl_env
bsl_stream_viewer
bsl_stream_viewer --stream_name 'Epoc X Motion' --bp_off;
```


# 2025-07-01 - Got Epoc X Info
```
device: {'path': b'\\\\?\\HID#VID_1234&PID_ED02&MI_01#9&2bf47d7c&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}', 'vendor_id': 4660, 'product_id': 60674, 'serial_number': 'UD20221202006756', 'release_number': 6, 'manufacturer_string': 'Emotiv', 'product_string': 'EEG Signals', 'usage_page': 65535, 'usage': 2, 'interface_number': 1}

Crypto Key:
bytearray(b'6566565666756557')

```

# 2025-07-02 - Official Emotiv Services on Windows to see Sensor/EEG Quality
### not yet working programatically
```
## List services
powershell Get-Service | Format-Table Name, DisplayName, Status


```


# Required Python Packages
```bash
mne_qt_browser mne-lsl

```


# Linux
```bash
sudo chmod 0666 /dev/hidraw*
mamba activate lsl_env
mamba activate lsl_env; bsl_stream_viewer --stream_name 'Epoc X' --record-dir '/media/halechr/MAX/cloud/University of Michigan Dropbox/Pho Hale/Personal/LabRecordedEEG' --bp_low 1.0 --bp_high 58.0;

```


# macOS
```bash
brew install hidapi
uv remove hid
uv add hidapi

```



### Not working `pip install hid`
```bash
➜  emotiv-lsl git:(main) uv add hid
Resolved 219 packages in 735ms
Prepared 1 package in 50ms
Installed 1 package in 5ms
 + hid==1.0.8
➜  emotiv-lsl git:(main) ✗ uv sync --all-extras
Resolved 219 packages in 1ms
Audited 147 packages in 0.07ms
➜  emotiv-lsl git:(main) ✗ source .venv/bin/activate
(emotiv-lsl) ➜  emotiv-lsl git:(main) ✗ python main.py
Traceback (most recent call last):
  File "/Users/pho/repo/EmotivEpocRepos2025/emotiv-lsl/main.py", line 2, in <module>
    from emotiv_lsl.emotiv_epoc_x import EmotivEpocX
  File "/Users/pho/repo/EmotivEpocRepos2025/emotiv-lsl/emotiv_lsl/emotiv_epoc_x.py", line 1, in <module>
    import hid
  File "/Users/pho/repo/EmotivEpocRepos2025/emotiv-lsl/.venv/lib/python3.11/site-packages/hid/__init__.py", line 31, in <module>
    raise ImportError(error)
ImportError: Unable to load any of the following libraries:libhidapi-hidraw.so libhidapi-hidraw.so.0 libhidapi-libusb.so libhidapi-libusb.so.0 libhidapi-iohidmanager.so libhidapi-iohidmanager.so.0 libhidapi.dylib hidapi.dll libhidapi-0.dll
```

### Thought it was close to working, but got
```bash
(emotiv-lsl) ➜  emotiv-lsl git:(main) ✗ python main.py
crypto_key: bytearray(b'6566565666756557')
Generated source_id: '-4294060996428985742' for StreamInfo with name 'Epoc X', type 'EEG', channel_count 14, nominal_srate 128, and channel_format 1.
...
ff05:113d:6fdd:2c17:a643:ffe2:1bd1:3cd2 to interface ::1 (Can't assign requested address)
Traceback (most recent call last):
  File "/Users/pho/repo/EmotivEpocRepos2025/emotiv-lsl/main.py", line 14, in <module>
    emotiv_epoc_x.main_loop()
  File "/Users/pho/repo/EmotivEpocRepos2025/emotiv-lsl/emotiv_lsl/emotiv_base.py", line 59, in main_loop
    hid_device = hid.Device(path=device['path'])
                 ^^^^^^^^^^
AttributeError: module 'hid' has no attribute 'Device'. Did you mean: 'device'?
(emotiv-lsl) ➜  emotiv-lsl git:(main) ✗
```


## 2025-08-27 - tiny10_EEG
```
git clone https://github.com/CommanderPho/emotiv-lsl.git
cd emotiv-lsl/
eval "$(micromamba.exe shell hook --shell bash)"
micromamba create -n lsl_env python=3.8
micromamba activate lsl_env
micromamba install -c conda-forge liblsl
pip install -r requirements_for_mamba.txt
micromamba install -c conda-forge attrs nptyping typing_extensions pyqtgraph pyinstaller

cp C:\Users\pho\repos\emotiv-lsl\hidapi-win\x64\hidapi.dll C:\Users\pho\micromamba\envs\lsl_env\Library\bin\hidapi.dll
pip install -e ..\bsl

```

## 2025-09-03 - working on rMBP 2023-16 in Mamba Env
`/Users/pho/micromamba/envs/lsl_env`
### First time setup
```bash
brew install labstreaminglayer/tap/lsl cmake qt
"${SHELL}" <(curl -L micro.mamba.pm/install.sh)
source ~/.zshrc
git clone https://github.com/CommanderPho/emotiv-lsl.git
cd emotiv-lsl/
micromamba create -n lsl_env python=3.8
micromamba activate lsl_env
micromamba install -c conda-forge liblsl
pip install -r requirements_for_mamba.txt
```

micromamba activate lsl_env

micromamba install nptyping attrs typing_extensions
python main.py

```


# 2025-09-05 - rMBP Data Acq freezing after several minutes of recording. `emotiv-lsl` looks fine, it's the `bsl_stream_viewer`s that look locked up. 
```bash
micromamba activate lsl_env; bsl_stream_viewer --stream_name 'Epoc X' --bp_low 1.0 --bp_high 58.0

micromamba activate lsl_env; bsl_stream_viewer --stream_name 'Epoc X Motion' --bp_off --CAR_off

micromamba activate lsl_env; bsl_stream_viewer --bp_off --CAR_off

```


```bash

open /usr/local/opt/labrecorder/LabRecorder/LabRecorder.app

```


# Apogee Windows Native 2025-10-20
```
micromamba install git pip
pip install git+https://github.com/CommanderPho/phopylslhelper.git


```

# 2025-11-04 - Completely without Conda on RaspPi/Linux

```bash
sudo apt update

sudo apt install python3-pyqt5


# Preferred (Bookworm/Ubuntu 22.04+)
sudo apt install -y liblsl liblsl-dev

# If the above package name isn’t found on your distro:
sudo apt install -y liblsl2 liblsl-dev
# Verify it’s visible:
ldconfig -p | grep liblsl

```