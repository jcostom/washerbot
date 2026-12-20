# washerbot

For quite a while I've been using one of the Etekcity smart plugs with my ghcr.io/jcostom/plugmon container to monitor our washer. For whatever reason, it's become impossibly hard to come by any of those plugs, apart from the outdoor ones.

So, I'm flipping to a Kasa plug that's got energy monitoring. In my case I've got one of their KP115 models, but with the Kasa API, pretty much any plug with energy monitoring should be able to get the job done.

Check out the accompanying example docker-compose file for the variables you need defined. At a minimum, you need the IP of the plug, and your Telegram bot info.

As a bonus compared vs plugmon, this doesn't need Internet access, as the python-kasa module does all local communication with the plug.

As of v1.0 of the container, multiple notification types are supported. Yes, you can do multiple notification types simultaneously too!

## Plugs and firmware (1.1.0)

As of 1.1.0, washerbot uses current python-kasa (0.13). It still talks to the plug directly on your LAN; nothing goes through TP-Link's cloud.

- Plugs on older firmware (the original, unauthenticated local protocol) work with no extra settings, same as before.
- Plugs on newer firmware, and Tapo plugs with energy monitoring, use TP-Link's newer authenticated local protocol. For those, also pass KASA_USERNAME and KASA_PASSWORD (your TP-Link / Kasa app login).

washerbot first sends a UDP discovery probe to PLUG_IP to work out which protocol the plug speaks. If your network blocks that, it falls back to connecting directly with the original protocol (startup takes about 5 seconds longer).

## Other settings

- ONPOWER / OFFPOWER (watts, defaults 3.0 / 1.2): the washer counts as running above ONPOWER and finished when it drops below OFFPOWER.
- INTERVAL (seconds, default 300): how often to read the plug.
- DEBUG=1 for more detail in the logs.

If the plug is unreachable, washerbot logs a warning and tries again on the next read instead of exiting. A notification service that fails doesn't stop the others.

## Health check

The image has a Docker HEALTHCHECK: the container shows as `unhealthy` if it hasn't read the plug successfully for 2 x INTERVAL plus 5 minutes.

## Setting up Pushover

1. Sign up for an account at the [Pushover](https://pushover.net/) website and install the app on your device(s). Make note of your User Key in the app. It's easy to find it in the settings.

2. Follow their [API Docs](https://pushover.net/api) to create yourself an app you intend to use.

3. Pass the variables USE_PUSHOVER (set this to 1!), PUSHOVER_APP_TOKEN, and PUSHOVER_USER_KEY into the container and magic will happen.

## Setting up Pushbullet

1. Sign up for an account at the Pushbullet website.

2. In the Settings > Account page, setup an API key.

3. Pass the variables USE_PUSHBULLET and PUSHBULLET_APIKEY to the container and wait for magic.

## Setting up Alexa Notifications

1. Add the "Notify Me" skill to your Alexa account

2. Note the accessCode value from the email you got from the skill.

3. Pass the variables USE_ALEXA and ALEXA_ACCESSCODE to the container, and wait for the glowing ring on your Echo!
