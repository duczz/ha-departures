<div align="center">

# Public Transport Departures

### Real-time bus, tram, subway and train departures for Home Assistant

[![HACS][hacs-badge]][hacs-url]
[![Home Assistant][ha-badge]][ha-url]
[![Version][version-badge]][release-url]

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=duczz&repository=ha-departures&category=integration)

</div>

---

Pick a stop on the map, choose your lines, and get sensors with the next departures, the expected time and the delay. The data comes from [Transitous](https://transitous.org/), a free and open public transport service covering more than 60 countries. No account or API key needed.

<p align="center">🚀 <a href="#installation">Installation</a> · ⚙️ <a href="#configuration">Configuration</a> · 🧩 <a href="#examples">Examples</a></p>

<p align="center">
  <img src="https://raw.githubusercontent.com/duczz/ha-departures/master/assets/departures-card.png" width="420" alt="Departures of a stop with line, destination, planned time, estimated time and delay">
</p>

<p align="center">Shown with the separate <a href="https://github.com/alex-jung/ha-departures-card">Departures Card</a>.</p>

---

<a id="about-this-fork"></a>
## 🛠️ About this fork

This project is a fork of [alex-jung/ha-departures](https://github.com/alex-jung/ha-departures), based on version 4.0.0. It started because configured lines stopped showing departures when the data source changed their internal IDs. What is different here:

- **Lines survive ID changes**: known changes are recognized automatically. For unclear cases, Home Assistant asks you to confirm the new line. Your sensors and their history are kept.
- **Rarely running lines show up**: departures are also found when they are far behind those of busier lines at the same stop.
- **Lines without departures stay configured**: changing the selection no longer drops, for example, a school bus during the holidays.
- **Vehicle symbols in the line selection**: a train and its replacement bus of the same name are easy to tell apart.

All changes are listed in the [releases][release-url]. Please report problems with this version [here](https://github.com/duczz/ha-departures/issues), not in the original project.

Already using the original? See [Switching from the original](#migration).

---

<a id="requirements"></a>
## 📦 Requirements

- Home Assistant **2026.6** or newer
- Internet access (the data is fetched from `api.transitous.org`)
- HACS (recommended) or manual install

<details>
<summary><b>Supported countries</b></summary>

<br>

Albania, Australia, Austria, Belgium, Bermuda, Bosnia and Herzegovina, Brazil, Bulgaria, Canada, Chile, Colombia, Croatia, Cyprus, Czechia, Denmark, Egypt, Estonia, Ethiopia, Finland, France, Germany, Greece, Hong Kong, Hungary, Iceland, India, Indonesia, Ireland, Israel, Italy, Japan, Korea, Kosovo, Latvia, Liechtenstein, Lithuania, Luxembourg, Malaysia, Mexico, Moldova, Monaco, Montenegro, Netherlands, New Zealand, North Macedonia, Norway, Oman, Poland, Portugal, Puerto Rico, Romania, Serbia, Singapore, Slovakia, Slovenia, Spain, Sweden, Switzerland, Thailand, Türkiye, Ukraine, United Arab Emirates, United Kingdom, United States

Coverage differs by region. The current list of data sources is on the [Transitous website](https://transitous.org/sources/).

</details>

---

<a id="installation"></a>
## 🚀 Installation

### HACS (recommended)

**One click:** use the button at the top of this page. It opens the repository in your Home Assistant. Then press **Download** and restart Home Assistant.

Or add it by hand:

1. Open **HACS** in Home Assistant
2. Open the three-dot menu → **Custom repositories**
3. Paste `https://github.com/duczz/ha-departures` and pick the type **Integration**
4. Click **Add**, then search for **Public Transport Departures** and download it
5. Restart Home Assistant

### Manual

1. Download `ha_departures.zip` from the [latest release][release-url]
2. Extract it into `<config>/custom_components/ha_departures/` (create the folder if needed)
3. Restart Home Assistant

---

<a id="configuration"></a>
## ⚙️ Configuration

Open **Settings → Devices & services → Add integration** and search for **Public Transport Departures**:

1. **Location**: choose a point on the map and a search radius
2. **Stop**: pick one of the stops found there
3. **Routes**: select the lines and directions you want to track. A symbol shows the kind of vehicle, e.g. 🚆 train or 🚌 bus
4. **Hub name**: name the new hub. Each name can only be used once

<details>
<summary><b>Screenshots</b></summary>

<br>

| 1. Location | 2. Stop | 3. Routes | 4. Hub name |
| :---: | :---: | :---: | :---: |
| ![Map with search radius](assets/setup-step-1.png) | ![Stop selection](assets/setup-step-2.png) | ![Route selection](assets/setup-step-3.png) | ![Hub name](assets/setup-step-4.png) |

</details>

Repeat this for every stop you need. Each stop becomes a hub of its own.

> [!TIP]
> The list only contains lines that depart from the selected stop and are among its next departures. If a line is missing, for example a school bus during the holidays, try again when it runs.

If nothing is found or the service cannot be reached, the dialog shows an error and you can try again.

### Add or remove lines

Click the gear icon of the hub under **Settings → Devices & services**, change the selection and submit. The sensors of the other lines keep their entity IDs and history. The same applies when you rename a hub.

- Lines marked **currently no departures** are configured but not running at the moment. Keep them selected if you still need them: once removed, you can only add them again when they run.
- The sensors of a removed line are deleted.
- At least one line has to stay selected. To stop tracking a stop, delete the hub.

---

<a id="sensors"></a>
## 📊 Sensors

All sensors of a hub are grouped under one device. Every selected line gets three:

| Sensor | State | Description |
| --- | --- | --- |
| `<hub>-<line>-<destination>` | Timestamp | Scheduled time of the next departure. Lists up to 10 departures in the attribute `times`, including cancelled ones. For lines that rarely run it can be just one |
| `<hub>-<line>-<destination>-expected departure` | Timestamp | Expected time of the next departure that is not cancelled. Without real-time data, this is the scheduled time |
| `<hub>-<line>-<destination>-delay` | Minutes | Delay of the next departure that is not cancelled. `unknown` without real-time data |

Each hub also has a diagnostic sensor `<hub>-last update` with the time of the last successful refresh.

The data is refreshed every minute. If the service cannot be reached, the sensors keep working with the last known data for up to 5 minutes before they become `unavailable`.

<details>
<summary><b>Contents of the <code>times</code> attribute</b></summary>

<br>

| Key | Description |
| --- | --- |
| `planned` | Scheduled departure |
| `estimated` | Expected departure |
| `delay` | Delay in minutes, empty without real-time data |
| `cancelled` | Whether the departure is cancelled |
| `head_sign` | Destination shown on the vehicle |
| `scheduled_track` / `track` | Planned and current track or platform |
| `alerts` | Whether there are service alerts |
| `trip_id` | ID of the trip at the data source |

</details>

---

<a id="examples"></a>
## 🧩 Examples

Replace the entity IDs with your own.

### Departures Card

The [Departures Card](https://github.com/alex-jung/ha-departures-card) shown above is made for this integration. It is a separate project; its documentation covers installation and options.

```yaml
type: custom:departures-card
title: Departures
entities:
  - entity: sensor.central_station_5_airport
  - entity: sensor.central_station_5_city_park
```

### Entities card

Works without any extra card. `time_format: time` shows the time of day, `relative` shows "in 5 minutes". It requires Home Assistant 2026.7 or newer.

```yaml
type: entities
title: Central Station
entities:
  - entity: sensor.central_station_5_airport_expected_departure
    name: 5 → Airport
    time_format: time
  - entity: sensor.central_station_5_airport_delay
    name: Delay
```

### Timer Bar Card

[Timer Bar Card](https://github.com/rianadon/timer-bar-card) shows the time left until the next departure as a bar.

```yaml
type: custom:timer-bar-card
name: Central Station
invert: true
entities:
  - entity: sensor.central_station_5_airport
    name: 5 → Airport
    bar_width: 30%
    guess_mode: true
    end_time:
      state: true
```

### Notification before departure

This automation notifies you 10 minutes before the bus leaves. It uses the expected departure, so delays are taken into account.

```yaml
alias: Time to leave
triggers:
  - trigger: time
    at:
      entity_id: sensor.central_station_5_airport_expected_departure
      offset: "-00:10:00"
actions:
  - action: persistent_notification.create
    data:
      title: Time to leave
      message: Line 5 to the airport leaves in 10 minutes.
```

---

<a id="troubleshooting"></a>
## ❓ Troubleshooting

**A sensor is `unknown`.** There is no upcoming departure for this line in the data right now. This is normal for lines that rarely run.

**A repair issue says that a line may have a new ID.** The data source sometimes changes the internal ID of a line. Most changes are recognized automatically. If not, Home Assistant shows an issue under **Settings → System → Repairs**:

- Same line? Check the destination and confirm the new route. Your sensors keep their entity IDs and history.
- A different line, or yours is just not running at the moment? Ignore the issue.

**Something else?** Open an [issue](https://github.com/duczz/ha-departures/issues) and include your version, the stop and the line.

---

<a id="migration"></a>
## 🔄 Switching from the original

1. Add this repository in HACS as described under [Installation](#installation) and download it. It replaces the files of the original integration.
2. Restart Home Assistant.

Hubs created with version 3.0.0 or newer are kept, including their sensors. Hubs from older versions have to be deleted and added again.

> [!NOTE]
> The first start converts the internal IDs of the sensors. If you go back to the original afterwards, it creates new sensors.

---

## 🤝 Contributing

Pull requests are welcome. For larger changes, please open an issue first. See the [contribution guidelines](CONTRIBUTING.md).

---

## Credits

- Originally created by [@alex-jung](https://github.com/alex-jung): [alex-jung/ha-departures](https://github.com/alex-jung/ha-departures)
- Data provided by [Transitous](https://transitous.org/) and its [data sources](https://transitous.org/sources/)

Released under the [MIT License](LICENSE).

[hacs-badge]: https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge&logo=homeassistantcommunitystore&logoColor=white
[hacs-url]: https://hacs.xyz
[ha-badge]: https://img.shields.io/badge/Home%20Assistant-2026.6%2B-41BDF5.svg?style=for-the-badge&logo=homeassistant&logoColor=white
[ha-url]: https://www.home-assistant.io
[version-badge]: https://img.shields.io/github/v/release/duczz/ha-departures.svg?style=for-the-badge&logo=github&logoColor=white&color=22c55e
[release-url]: https://github.com/duczz/ha-departures/releases/latest
