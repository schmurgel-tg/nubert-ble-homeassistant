# Nubert BLE

Control your Nubert nuPro speakers from Home Assistant over local Bluetooth.
Adjust volume, select inputs and tune the sound without a cloud service or account.
Connect through Home Assistant's Bluetooth adapter or an **active ESPHome Bluetooth proxy**.

This independent community integration is not affiliated with Nubert.
Version **0.2.0** is the first stable release of this fork. Marketplace catalog approval is not claimed.

## Supported models and controls

| Model | Bluetooth name | Support |
|---|---|---|
| nuPro X-4000 / X-2 | `nubert X-2 <suffix>` | Original integration support retained |
| nuPro XS-7500 | `nubert X-BASE` | Extended support, tested by the owner through an ESPHome proxy |

Both profiles provide power, volume, mute, input selection, Bass, Mid-High, Balance,
five-band equalizer, Loudness, highpass, subwoofer crossover, analog gain and presets.
The XS-7500 also provides Wide Sound, channel selection, display content and lighting,
auto power and a manual status refresh. English and German translations are included.

On the XS-7500, volume changes made through HDMI-CEC appear in Home Assistant.
Available inputs are AUX, Bluetooth, Wireless, Coaxial 1/2, Optical 1/2, USB and
Port (HDMI-ARC). Sound settings and ranges follow the selected model.
Other Nubert models are not currently supported.

## Requirements

- **Home Assistant 2026.11.0 or newer**, with the Bluetooth integration enabled.
- A supported local Bluetooth adapter (Linux/BlueZ) or an active ESPHome Bluetooth
  proxy in range, with a free connection slot. Passive scanning alone is insufficient.
- Close X-Remote, nRF Connect and other apps connected to the speaker: only one
  Bluetooth management connection can be used at a time.

2026.11.0 is the supported release baseline for the native Marketplace and Bluetooth stack.
Older Home Assistant versions have not been validated; it is not a BLE protocol requirement.

<!-- ha-marketplace:exclude-start -->
## Installation

Add `https://github.com/schmurgel-tg/nubert-ble-homeassistant` as a custom integration
repository in the **Home Assistant Marketplace**, then install **Nubert BLE**.
Enable pre-release versions when installing a beta and restart Home Assistant as prompted.
See the [Marketplace guide](https://www.home-assistant.io/integrations/marketplace/)
for adding custom repositories. The repository retains `hacs.json` for the Marketplace;
a separate HACS installation is not required on supported Home Assistant versions.

For a manual installation, copy `custom_components/nubert_ble/` from the chosen release
into your Home Assistant `config/custom_components/` directory, then restart Home Assistant.
Back up Home Assistant before upgrading, and keep existing integration entries when updating.
<!-- ha-marketplace:exclude-end -->

## Configuration and everyday use

Open **Settings > Devices & services** and configure the discovered **Nubert BLE** device,
or select **Add integration > Nubert BLE**. Automatic model selection uses the Bluetooth
name. If the name is ambiguous, choose the model explicitly during setup or through
the integration's **Configure** option.
Choose the actual speaker model: command meanings differ, so an XS-7500 advertising as
`nubert X-BASE` must not use the X-2 profile.

Use the media player for power, volume, mute and inputs. Sound sliders and switches
are grouped as **Tone / Ton**; equalizer bands are ordered from low to high frequency.
Balance, analog gain, channel, display, auto power, preset saving and **Refresh status**
are in the device's **Configuration** section.

Use **Preset / Klangprofil** to load a preset. **Save preset** is a separate, explicit
action that saves to the chosen slot and activates it on the XS-7500. **Custom / Individuell**
means the speaker reports custom settings. **Refresh status** reads the current settings
from the speaker when needed; normal XS-7500 updates and reconnects happen automatically.

### XS-7500 with a changing Bluetooth address

Keep the existing Nubert BLE entry. Open its menu under **Settings > Devices & services**
and select **Reconfigure**. If the address changed, enter the current MAC address shown
by the Bluetooth scanner or proxy and save. If several speakers have the same name,
identify yours by observing which address appears when you switch it back on.

Enable **Allow name-based rediscovery after address changes** once to let that entry
follow future changes automatically. You can turn it off in the same form, even when
the speaker is offline. The integration tries the last confirmed address first. When
that connection fails, it looks for one freshly advertising address with the full
Bluetooth name, then checks the device name and Nubert service over a read-only GATT
connection before saving the address. Two fresh matching addresses defer the change.

This is heuristic rediscovery. Another speaker advertising the same full name and
providing the same GATT interface can pass the check, including when your speaker is
out of range. Keep automatic rediscovery disabled and reassign manually in that case.
Upgrading preserves the existing device, entities and settings. The connection starts
its regular status reads after reassignment and does not replay stored speaker settings.

## Limitations and help

- The owner reports successful XS-7500 integrated hardware tests with beta 7.
  This does not establish compatibility with every firmware version or Bluetooth setup.
  X-4000 / X-2 support is retained, but a new physical regression run is still outstanding.
- **Start Bluetooth pairing / Bluetooth-Kopplung starten** opens Bluetooth audio pairing
  through the existing button, now also available for XS-7500. Pairing ends automatically;
  an active/finished pairing state is not reported in Home Assistant.
- Bluetooth reset remains unavailable. XS tests indicate a pairing reset rather than a
  factory reset; deletion of stored audio pairings is not separately verified. Factory reset
  is not implemented.
- Preset saving has no recognizable success acknowledgement. The save control cannot
  confirm that the speaker stored the preset.
- X-2 power and preset feedback is not hardware-verified. Power and EQ start as unknown
  instead of assuming the speaker is on with a flat EQ. Explicit X-2 power and preset
  actions retain optimistic feedback; XS-7500 state updates follow device feedback.
- The workaround for missing Bluetooth notification descriptors supports ESPHome proxies.
  It does not resolve the corresponding macOS/CoreBluetooth limitation.

If the device is unavailable, check Bluetooth range, proxy connection capacity and whether
another app is connected. Report problems in this fork's
[issue tracker](https://github.com/schmurgel-tg/nubert-ble-homeassistant/issues).
For diagnostic logging, protocol details and model differences, see the
[protocol reference](docs/protocol.md). Test evidence and remaining checks are maintained in
[hardware test status](docs/hardware-tests.md).

<!-- ha-marketplace:exclude-start -->
## Development

Install `requirements-test.txt` in a virtual environment and run `python -m pytest tests/`.
The suite uses real Bleak/ESPHome classes with a mocked proxy API and stub Home Assistant
boundaries; it does not replace full Home Assistant or physical device testing.
<!-- ha-marketplace:exclude-end -->

## Credits and license

Originally developed by [@DatNoHand](https://github.com/DatNoHand) in
[DatNoHand/nubert-ble-homeassistant](https://github.com/DatNoHand/nubert-ble-homeassistant).
This fork is maintained by [@schmurgel-tg](https://github.com/schmurgel-tg), with XS-7500
support and ESPHome proxy improvements. The integration uses an original community icon,
not an official Nubert logo.

Licensed under the [MIT License](LICENSE). The original copyright and license notices are preserved.

The original upstream AI disclosure, referring to the original X-2 implementation, is retained:

> **AI-assisted disclosure.** This integration, including the protocol reverse-engineering, the integration code, and this documentation, was built in collaboration with Claude Sonnet 5 (Anthropic), directed and reviewed by a human throughout. Every opcode in [`docs/protocol.md`](docs/protocol.md) was validated against the real speaker before being marked confirmed. Open an issue if something doesn't match your unit.

XS-7500 and proxy contributions are also AI-assisted. Their hardware evidence and remaining
validation are recorded separately in [hardware test status](docs/hardware-tests.md).
