#!/usr/bin/env python3
"""washerbot - notify when the washer finishes, by watching a Kasa plug's power draw."""

import asyncio
import logging
import os
import signal
import sys
import time

import requests
from kasa import (AuthenticationError, Credentials, Device, DeviceConfig,
                  Discover, KasaException, Module)

VER = '1.1.0'
USER_AGENT = f'washerbot.py/{VER}'
HEARTBEAT = '/tmp/washerbot.heartbeat'
HTTP_TIMEOUT = (5, 30)  # (connect, read) seconds for notification services
PLUG_TIMEOUT = 10       # seconds for each plug request

logger = logging.getLogger('washerbot')


class PlugError(Exception):
    """The plug answered, but not with something usable."""


# --- Configuration ---

def env(*names: str, default: str = '') -> str:
    """The first of the given variables that is set and non-empty.

    Lets the older names (USETELEGRAM, CHATID, MYTOKEN, ...) keep working.
    """
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


def env_flag(*names: str) -> bool:
    return env(*names, default='0') not in ('0', 'false', 'False', 'no')


def load_settings() -> dict:
    s = {
        'plug_ip': env('PLUG_IP'),
        'kasa_username': env('KASA_USERNAME'),
        'kasa_password': env('KASA_PASSWORD'),
        'use_telegram': env_flag('USE_TELEGRAM', 'USETELEGRAM'),
        'telegram_chatid': env('TELEGRAM_CHATID', 'CHATID'),
        'telegram_token': env('TELEGRAM_TOKEN', 'MYTOKEN'),
        'use_pushover': env_flag('USE_PUSHOVER', 'USEPUSHOVER'),
        'pushover_app_token': env('PUSHOVER_APP_TOKEN'),
        'pushover_user_key': env('PUSHOVER_USER_KEY'),
        'use_pushbullet': env_flag('USE_PUSHBULLET', 'USEPUSHBULLET'),
        'pushbullet_apikey': env('PUSHBULLET_APIKEY'),
        'use_alexa': env_flag('USE_ALEXA', 'USEALEXA'),
        'alexa_accesscode': env('ALEXA_ACCESSCODE'),
    }
    if not s['plug_ip']:
        raise ValueError('PLUG_IP is required')
    if bool(s['kasa_username']) != bool(s['kasa_password']):
        raise ValueError('set both KASA_USERNAME and KASA_PASSWORD, or neither')

    try:
        s['offpower'] = float(env('OFFPOWER', default='1.2'))
        s['onpower'] = float(env('ONPOWER', default='3.0'))
        s['interval'] = int(env('INTERVAL', default='300'))
    except ValueError as e:
        raise ValueError(f'OFFPOWER and ONPOWER must be numbers, INTERVAL an integer ({e})')
    if s['interval'] < 1:
        raise ValueError('INTERVAL must be at least 1')
    if s['offpower'] > s['onpower']:
        raise ValueError('OFFPOWER must not be greater than ONPOWER')

    needs = {
        'use_telegram': ('TELEGRAM_CHATID', 'TELEGRAM_TOKEN'),
        'use_pushover': ('PUSHOVER_APP_TOKEN', 'PUSHOVER_USER_KEY'),
        'use_pushbullet': ('PUSHBULLET_APIKEY',),
        'use_alexa': ('ALEXA_ACCESSCODE',),
    }
    for flag, required in needs.items():
        missing = [n for n in required if s[flag] and not s[n.lower()]]
        if missing:
            raise ValueError(f'{flag.upper()} is on but {", ".join(missing)} is not set')
    if not any(s[flag] for flag in needs):
        logger.warning('No notification service is turned on; '
                       'washerbot will only log.')
    return s


# --- Notifications ---

def post(url: str, **kwargs) -> None:
    r = requests.post(url, timeout=HTTP_TIMEOUT,
                      headers={'User-Agent': USER_AGENT, **kwargs.pop('headers', {})},
                      **kwargs)
    r.raise_for_status()


async def send_telegram(msg: str, chat_id: str, token: str) -> None:
    # Plain Bot API call. The token is part of the URL, so errors from this
    # are passed through redact() before they are logged.
    await asyncio.to_thread(post, f'https://api.telegram.org/bot{token}/sendMessage',
                            data={'chat_id': chat_id, 'text': msg})


def redact(text: str, s: dict) -> str:
    """Remove secrets from text that is about to be logged."""
    for key in ('telegram_token', 'pushover_app_token', 'pushover_user_key',
                'pushbullet_apikey', 'alexa_accesscode'):
        if s[key]:
            text = text.replace(s[key], '***')
    return text


async def send_pushover(msg: str, token: str, user: str) -> None:
    await asyncio.to_thread(post, 'https://api.pushover.net/1/messages.json',
                            data={'token': token, 'user': user, 'message': msg})


async def send_pushbullet(msg: str, apikey: str) -> None:
    await asyncio.to_thread(post, 'https://api.pushbullet.com/v2/pushes',
                            json={'type': 'note', 'body': msg},
                            headers={'Authorization': f'Bearer {apikey}'})


async def send_alexa(msg: str, access_code: str) -> None:
    await asyncio.to_thread(post, 'https://api.notifymyecho.com/v1/NotifyMe',
                            json={'notification': msg, 'accessCode': access_code})


async def send_notifications(msg: str, s: dict) -> None:
    """Send to every service that is turned on. One failing doesn't stop the rest."""
    senders = []
    if s['use_telegram']:
        senders.append(('Telegram', send_telegram(msg, s['telegram_chatid'],
                                                  s['telegram_token'])))
    if s['use_pushover']:
        senders.append(('Pushover', send_pushover(msg, s['pushover_app_token'],
                                                  s['pushover_user_key'])))
    if s['use_pushbullet']:
        senders.append(('Pushbullet', send_pushbullet(msg, s['pushbullet_apikey'])))
    if s['use_alexa']:
        senders.append(('Alexa', send_alexa(msg, s['alexa_accesscode'])))

    results = await asyncio.gather(*(c for _, c in senders), return_exceptions=True)
    for (name, _), result in zip(senders, results):
        if isinstance(result, BaseException):
            # A requests error includes the URL, and Telegram's has the token.
            logger.warning(f'{name} notification failed: {redact(str(result), s)}')
        else:
            logger.info(f'{name} notification sent.')


# --- The plug ---

class Plug:
    """Keeps one connection to the plug, and reconnects after errors."""

    def __init__(self, host: str, username: str = '', password: str = ''):
        self.host = host
        self.credentials = Credentials(username, password) if username else None
        self.config: DeviceConfig | None = None  # what worked last time
        self.dev: Device | None = None

    async def _connect(self) -> Device:
        if self.config is not None:
            return await Device.connect(config=self.config)

        # Discovery works out which protocol the plug speaks: older firmware
        # uses the original local protocol, newer firmware (and Tapo) KLAP,
        # which needs your TP-Link account details.
        dev = None
        try:
            dev = await Discover.discover_single(self.host, credentials=self.credentials,
                                                 timeout=PLUG_TIMEOUT)
        except AuthenticationError:
            raise
        except KasaException as e:
            logger.debug(f'Discovery of {self.host} failed: {e}')
        if dev is None:
            # Discovery uses UDP, which some networks block. Fall back to
            # connecting directly with the original protocol.
            logger.debug(f'Connecting to {self.host} directly.')
            dev = await Device.connect(config=DeviceConfig(
                host=self.host, credentials=self.credentials, timeout=PLUG_TIMEOUT))
        return dev

    async def connect(self) -> Device:
        dev = await self._connect()
        try:
            await dev.update()
        except BaseException:
            await dev.disconnect()
            raise
        if Module.Energy not in dev.modules:
            await dev.disconnect()
            raise PlugError(f'{dev.model} at {self.host} has no energy monitoring')
        if self.config is None:
            logger.info(f'Connected to {dev.alias!r} ({dev.model}) at {self.host}.')
        self.config = dev.config
        self.dev = dev
        return dev

    async def disconnect(self) -> None:
        if self.dev is not None:
            try:
                await self.dev.disconnect()
            except Exception:
                pass
            self.dev = None

    async def ensure_on(self) -> None:
        dev = self.dev or await self.connect()
        if not dev.is_on:
            logger.info(f'Plug {self.host} was off; switching it on.')
            await dev.turn_on()

    async def watts(self) -> float:
        dev = self.dev or await self.connect()
        await dev.update()
        watts = dev.modules[Module.Energy].current_consumption
        if watts is None:
            raise PlugError('plug did not report its power draw')
        return float(watts)


# --- Health ---

def touch_heartbeat() -> None:
    try:
        with open(HEARTBEAT, 'w') as f:
            f.write(str(time.time()))
    except OSError:
        pass


def healthcheck() -> int:
    """Exit status for Docker's HEALTHCHECK: 0 if the plug was read recently."""
    try:
        interval = int(os.getenv('INTERVAL') or 300)
        age = time.time() - os.path.getmtime(HEARTBEAT)
    except (OSError, ValueError):
        return 1
    return 0 if age < 2 * interval + 300 else 1


# --- Main loop ---

class Washer:
    def __init__(self, s: dict):
        self.s = s
        self.running = False

    async def update(self, watts: float) -> None:
        if not self.running:
            if watts > self.s['onpower']:
                logger.info(f'Transition from stopped to running: {watts}')
                self.running = True
            else:
                logger.debug(f'Washer remains stopped: {watts}')
        elif watts < self.s['offpower']:
            logger.info(f'Transition from running to stopped: {watts}')
            self.running = False
            now = time.strftime('%B %d, %Y at %H:%M')
            await send_notifications(
                f'Washer finished on {now}. Go switch out the laundry!', self.s)
        else:
            logger.debug(f'Washer remains running: {watts}')


async def run(s: dict, stop: asyncio.Event) -> None:
    plug = Plug(s['plug_ip'], s['kasa_username'], s['kasa_password'])
    washer = Washer(s)
    switched_on = False

    while not stop.is_set():
        try:
            if not switched_on:
                logger.info(f'Ensuring plug {s["plug_ip"]} is switched on.')
                await plug.ensure_on()
                switched_on = True
            await washer.update(await plug.watts())
            touch_heartbeat()
        except AuthenticationError as e:
            logger.warning(f'Plug rejected the login ({e}). '
                           'Check KASA_USERNAME / KASA_PASSWORD.')
            await plug.disconnect()
        except (KasaException, PlugError, OSError, asyncio.TimeoutError) as e:
            logger.warning(f'Could not read plug {s["plug_ip"]}: {e}')
            await plug.disconnect()
        except Exception:  # a bug; log it and keep running
            logger.exception('Unexpected error')
            await plug.disconnect()

        try:
            await asyncio.wait_for(stop.wait(), timeout=s['interval'])
        except asyncio.TimeoutError:
            pass

    await plug.disconnect()


async def amain(s: dict) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    # docker stop sends SIGTERM; finish cleanly instead of waiting to be killed.
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await run(s, stop)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == '--healthcheck':
        return healthcheck()

    debug = env_flag('DEBUG')
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO,
                        format='[%(levelname)s] %(asctime)s %(message)s',
                        datefmt='[%d %b %Y %H:%M:%S %Z]')
    # urllib3 logs request URLs at DEBUG, and Telegram's has the bot token;
    # kasa and asyncio are chatty. Keep them quiet so DEBUG=1 stays safe.
    for name in ('urllib3', 'charset_normalizer', 'kasa', 'asyncio'):
        logging.getLogger(name).setLevel(logging.WARNING)

    logger.info(f'Startup {USER_AGENT}.')
    try:
        s = load_settings()
    except ValueError as e:
        logger.error(f'Configuration error: {e}. Exiting.')
        return 1

    asyncio.run(amain(s))
    logger.info('Stopped.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
