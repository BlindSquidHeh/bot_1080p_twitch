import logging
import httpx
import m3u8
import random
import uuid
import urllib.parse
import re
import io
from telegram import Update
from telegram.ext import ApplicationBuilder, MessageHandler, CommandHandler, ContextTypes, filters, Application
from config import TWITCH_DEVICE_ID, TWITCH_AUTH_TOKEN, TWITCH_CLIENT_ID, TELEGRAM_BOT_TOKEN

# Настройка логов
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Заголовки для Twitch GraphQL
HEADERS = {
    "Client-ID": TWITCH_CLIENT_ID,
    "Authorization": f"OAuth {TWITCH_AUTH_TOKEN}",
    "Device-ID": TWITCH_DEVICE_ID,
    "Content-Type": "text/plain;charset=UTF-8",
}

# Прокси из США
PROXY_HOST = "http://fnopuccr:ikefxtb0h1v4@23.95.150.145:6114"

# Проверка версии httpx
logger.info(f"Используется httpx версии: {httpx.__version__}")

# Получение токена и сигнатуры
def get_access_token(channel):
    url = "https://gql.twitch.tv/gql"
    payload = {
        "operationName": "PlaybackAccessToken_Template",
        "variables": {
            "isLive": True,
            "login": channel,
            "isVod": False,
            "vodID": "",
            "playerType": "site",
            "platform": "web"
        },
        "query": """
        query PlaybackAccessToken_Template(
            $login: String!, 
            $isLive: Boolean!, 
            $vodID: ID!, 
            $isVod: Boolean!, 
            $playerType: String!, 
            $platform: String!
        ) {
          streamPlaybackAccessToken(channelName: $login, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isLive) {
            value
            signature
            authorization {
              isForbidden
              forbiddenReasonCode
            }
          }
          videoPlaybackAccessToken(id: $vodID, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isVod) {
            value
            signature
          }
        }
        """
    }

    try:
        # Настройка прокси через HTTPTransport
        proxy_transport = httpx.HTTPTransport(proxy=PROXY_HOST)
        with httpx.Client(transport=proxy_transport, timeout=10) as client:
            r = client.post(url, json=payload, headers=HEADERS)
            r.raise_for_status()
            data = r.json()
    except httpx.HTTPError as e:
        logger.error(f"Ошибка получения токена через прокси: {e}")
        # Пробуем без прокси
        try:
            with httpx.Client(timeout=10) as client:
                r = client.post(url, json=payload, headers=HEADERS)
                r.raise_for_status()
                data = r.json()
            logger.info("Успешно получен токен без прокси")
        except httpx.HTTPError as e:
            logger.error(f"Ошибка без прокси: {e}")
            return None, None
    except Exception as e:
        logger.error(f"Неожиданная ошибка при получении токена: {e}")
        return None, None

    token_data = data.get("data", {}).get("streamPlaybackAccessToken")
    if not token_data:
        logger.error(f"Ошибка в структуре данных: {data}")
        return None, None

    return token_data["value"], token_data["signature"]

# Получение ссылки на мастер-плейлист (верхний файл со всем стримом)
def get_best_m3u8(channel, token, sig):
    # Генерируем дополнительные параметры, как в примере
    p = random.randint(1, 10000000)
    play_session_id = str(uuid.uuid4())
    token_encoded = urllib.parse.quote(token)
    sig_encoded = urllib.parse.quote(sig)

    # Добавляем параметры для высокого качества и полного стрима
    url = f"https://usher.ttvnw.net/api/channel/hls/{channel}.m3u8"
    params = {
        "acmb": "eyJBcHBWZXJzaW9uIjoiYjFiNzNhYmItZTMxOC00ZmU3LWFmODAtMzIzZDhiNjA0ZWRlIn0=",
        "allow_source": "true",
        "browser_family": "chrome",
        "browser_version": "139.0",
        "cdm": "wv",
        "enable_score": "true",
        "fast_bread": "true",
        "include_unavailable": "true",
        "os_name": "Windows",
        "os_version": "NT 10.0",
        "p": str(p),
        "platform": "web",
        "play_session_id": play_session_id,
        "player_backend": "mediaplayer",
        "player_version": "1.43.0-rc.4",
        "playlist_include_framerate": "true",
        "reassignments_supported": "true",
        "sig": sig_encoded,
        "supported_codecs": "av1,h265,h264",
        "token": token_encoded,
        "transcode_mode": "cbr_v1"
    }

    # Собираем URL с параметрами
    url += "?" + "&".join(f"{k}={v}" for k, v in params.items())

    # Для проверки, можно fetching через прокси, но возвращаем URL
    logger.info(f"Сформирована ссылка на мастер-плейлист: {url}")

    return url

# Скачивание содержимого m3u8
def download_m3u8(url):
    try:
        proxy_transport = httpx.HTTPTransport(proxy=PROXY_HOST)
        with httpx.Client(transport=proxy_transport, timeout=10) as client:
            r = client.get(url)
            r.raise_for_status()
            return r.text
    except httpx.HTTPError as e:
        logger.error(f"Ошибка скачивания m3u8 через прокси: {e}")
        try:
            with httpx.Client(timeout=10) as client:
                r = client.get(url)
                r.raise_for_status()
            logger.info("Успешно скачано m3u8 без прокси")
            return r.text
        except httpx.HTTPError as e:
            logger.error(f"Ошибка без прокси: {e}")
            return None
    except Exception as e:
        logger.error(f"Неожиданная ошибка при скачивании m3u8: {e}")
        return None


# Обработчик сообщений
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message_text = update.message.text.strip()

    # Проверяем, является ли сообщение ссылкой на Twitch канал
    twitch_url_pattern = r'https?://(?:www\.)?twitch\.tv/([a-zA-Z0-9_]+)'
    match = re.match(twitch_url_pattern, message_text)
    if match:
        channel = match.group(1).lower()
    else:
        # Если не ссылка, предполагаем, что это название канала
        channel = message_text.lower()

    # Проверяем валидность канала (базовая проверка на длину и символы)
    if not re.match(r'^[a-zA-Z0-9_]{3,25}$', channel):
        await update.message.reply_text(f"Некорректное название канала или ссылка: {channel}. Используйте валидное имя канала (3-25 символов, буквы, цифры, подчёркивания).")
        return

    # Получаем токен и сигнатуру
    token, sig = get_access_token(channel)
    if not token or not sig:
        await update.message.reply_text(f"Не удалось получить токен для канала {channel}. Возможно, канал не существует или недоступен.")
        return

    # Получаем и скачиваем мастер-плейлист
    m3u8_url = get_best_m3u8(channel, token, sig)
    if not m3u8_url:
        await update.message.reply_text(f"Не удалось сформировать ссылку на поток для канала {channel}.")
        return

    m3u8_content = download_m3u8(m3u8_url)
    if not m3u8_content:
        await update.message.reply_text(f"Не удалось скачать содержимое m3u8 для канала {channel}. Проверь подключение или канал.")
        return

    # Отправляем содержимое как файл с помощью BytesIO
    bio = io.BytesIO(m3u8_content.encode('utf-8'))
    bio.seek(0)
    await update.message.reply_document(document=bio, filename=f"{channel}_stream.m3u8")



# Команда /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Привет! Пришли мне ссылку на канал Twitch или название канала для получения ссылки на стрим. Обязательно открой файл и проверь качество, может быть так, что файл с плохим качеством. В этой случае просто заново пришли ссылку или название канала и получишь новый файл. Делай так, пока качество не станет 1080p, но обычно сразу присылается 1080р.")



# Обработчик ошибок Telegram
async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Ошибка в Telegram: {context.error}")
    if update and update.message:
        await update.message.reply_text("Произошла ошибка, попробуйте позже.")

# Запуск бота
if __name__ == "__main__":
    try:
        app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
        app.add_handler(CommandHandler("start", start))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
        app.add_error_handler(error_handler)

        logger.info("Очищаем очередь getUpdates перед запуском...")
        with httpx.Client(timeout=10) as client:
            client.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates?offset=-1")

        print("Бот запущен...")
        app.run_polling()
    except Exception as e:
        logger.error(f"Ошибка при запуске бота: {e}")