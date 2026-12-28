# Move Along for Home Assistant

Change the settings of your [Move Along](https://getmovealong.com) motion alarms in Home Assistant: motion detection, sound and
light, silence, test mode, alarm length, sensitivity and check-in interval. It works on your own network, without
internet and without the Move Along server.

It is optional. Your hub shows motion, alarms, battery and more in Home Assistant through MQTT without it.

## What you need

- A Move Along Hub with firmware 0.10.1 or newer
- Home Assistant 2026.2 or newer with the [MQTT integration](https://www.home-assistant.io/integrations/mqtt/)
- An MQTT broker with encryption. If you use the Mosquitto app (add-on) of Home Assistant, this integration sets that up for you

## Install

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jfluhler&repository=move-along-home-assistant&category=integration)

1. Use the button above, or in [HACS](https://hacs.xyz) open the menu, choose **Custom repositories**, and add
   `https://github.com/jfluhler/move-along-home-assistant` as an **Integration**.
2. Find **Move Along** in HACS, download it, and restart Home Assistant.
3. Under **Settings > Devices & services**, choose **Add integration** and then **Move Along**.
4. Follow the steps. At the end you get one code. Enter it on the hub's page of the Move Along website, or on the hub's
   own setup page.

[The full guide](https://getmovealong.com/integrations#control) also covers other brokers, several hubs, and going back.

## What it changes in Mosquitto

Only after you agree, and only when needed:

- `/share/move_along/` gets a new certificate, made for the address of your Home Assistant. The key of its authority is
  thrown away at once, so nobody can make another one that your hub would trust.
- `/share/mosquitto/move_along.conf` turns on the encrypted port 8883, and the option `customize` is switched on so
  that Mosquitto reads it. If Mosquitto already has a certificate, that one is used instead.
- A login named `movealong-hub` with a random password. Like every login of the Mosquitto app, it can read and send
  everything on your broker.

If Mosquitto doesn't come back with encryption within a minute, all of this is undone and it runs as before.

Everything else stays as it is. When you remove the integration, these stay too, because your hub still uses them to
send its events. To undo them, delete the two files and the login, and restart Mosquitto.

## Security

- Every change is signed (HMAC-SHA256) with a key that only your Home Assistant and your hub have. A device that can
  only send to your broker can't silence an alarm.
- A signed change works once, for one hub, until that hub restarts.
- The hub accepts nothing over a connection without encryption, and none of this can change its Wi-Fi, its broker or who is in charge.
- The key is stored in Home Assistant's own storage and is part of its backups. Whoever controls your Home Assistant can
  turn your alarms off.
- The controls are settings in Home Assistant's sense, so voice assistants don't get them unless you choose that.

Found a problem? Please write to support@getmovealong.com rather than opening a public issue.

## Development

```
pip install pytest-homeassistant-custom-component paho-mqtt
pytest
```
