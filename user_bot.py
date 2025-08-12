from pyrogram import Client
from pyrogram.types import InputMediaPhoto, InputMediaVideo, InputMediaDocument
from dotenv import load_dotenv
import asyncio
import time
import logging
import os
from datetime import datetime, timedelta
from collections import defaultdict

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('user_bot.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Загрузка переменных окружения
load_dotenv()

# Параметры подключения
api_id = os.getenv('API_ID')
api_hash = os.getenv('API_HASH')
phone_number = os.getenv('PHONE_NUMBER')
source_channel_ids = [int(id.strip()) for id in os.getenv('SOURCE_CHANNEL_IDS', '').split(',')]
admin_bot_id = int(os.getenv('ADMIN_BOT_ID'))

# Создание клиента
app = Client("user_bot", api_id=api_id, api_hash=api_hash, phone_number=phone_number)

# Словарь для хранения последних обработанных сообщений
last_processed_messages = {}

# Словарь для группировки медиафайлов
media_groups = defaultdict(list)
group_timers = {}

async def process_media_group(group_id, messages):
    """Обрабатывает группу медиафайлов как единое целое"""
    try:
        if not messages:
            return
            
        logger.info(f"Обрабатываю группу медиафайлов {group_id} с {len(messages)} сообщениями")
        
        # Получаем первое сообщение группы
        first_message = messages[0]
        
        # Получаем информацию о канале
        chat = await app.get_chat(first_message.chat.id)
        source_info = f"Channel ID: {chat.id}"
        if chat.username:
            source_info += f" (@{chat.username})"
        if chat.title:
            source_info += f" - {chat.title}"
        
        # Собираем медиафайлы для отправки группой
        media_files = []
        caption = ""
        
        # Ищем caption в сообщениях группы
        for msg in messages:
            if msg.caption:
                caption = msg.caption
                logger.info(f"Найден caption в группе: {caption[:50]}...")
                break
        
        # Собираем все медиафайлы
        for msg in messages:
            if msg.photo:
                media_files.append(('photo', msg.photo.file_id))
                logger.info(f"Добавлено фото {msg.id} в группу")
            elif msg.video:
                media_files.append(('video', msg.video.file_id))
                logger.info(f"Добавлено видео {msg.id} в группу")
            elif msg.document:
                media_files.append(('document', msg.document.file_id))
                logger.info(f"Добавлен документ {msg.id} в группу")
        
        logger.info(f"Собрано {len(media_files)} медиафайлов для группы {group_id}")
        
        if media_files:
            if len(media_files) == 1:
                # Один файл - отправляем обычным способом
                media_type, file_id = media_files[0]
                if media_type == 'photo':
                    await app.send_photo(admin_bot_id, file_id, caption=caption)
                elif media_type == 'video':
                    await app.send_video(admin_bot_id, file_id, caption=caption)
                elif media_type == 'document':
                    await app.send_document(admin_bot_id, file_id, caption=caption)
                logger.info(f"Отправлен одиночный файл типа {media_type}")
            else:
                # Несколько файлов - отправляем как группу медиафайлов
                media_group = []
                for media_type, file_id in media_files:
                    if media_type == 'photo':
                        media_group.append(InputMediaPhoto(file_id))
                    elif media_type == 'video':
                        media_group.append(InputMediaVideo(file_id))
                    elif media_type == 'document':
                        media_group.append(InputMediaDocument(file_id))
                
                # Добавляем caption к первому элементу группы
                if media_group and caption:
                    media_group[0].caption = caption
                    logger.info(f"Добавлен caption к первому элементу группы: {caption[:50]}...")
                
                # Отправляем группу медиафайлов
                await app.send_media_group(admin_bot_id, media_group)
                logger.info(f"Отправлена группа из {len(media_group)} медиафайлов")
        
        logger.info(f"✅ Отправил группу медиафайлов {group_id} из {source_info} ({len(media_files)} файлов)")
            
    except Exception as e:
        logger.error(f"Ошибка обработки группы медиафайлов {group_id}: {e}")

async def check_channel_for_new_messages(channel_id):
    """Проверяет канал на новые сообщения"""
    try:
        # Получаем только последнее сообщение из канала
        messages = []
        async for message in app.get_chat_history(channel_id, limit=1):
            messages.append(message)
        
        if not messages:
            logger.info(f"Канал {channel_id}: нет сообщений")
            return
        
        # Берем только самое последнее сообщение
        latest_message = messages[0]
        
        # Получаем ID последнего обработанного сообщения для этого канала
        last_processed_id = last_processed_messages.get(channel_id, 0)
        
        # Проверяем, новое ли это сообщение
        if latest_message.id > last_processed_id:
            logger.info(f"Канал {channel_id}: найден новый пост {latest_message.id}")
            
            # Проверяем, является ли сообщение частью группы медиафайлов
            if latest_message.media_group_id:
                group_id = latest_message.media_group_id
                logger.info(f"Сообщение {latest_message.id} является частью группы медиафайлов {group_id}")
                
                # Получаем все сообщения этой группы
                group_messages = []
                found_all_group_messages = False
                
                # Ищем сообщения группы, начиная с последнего и идя назад
                async for message in app.get_chat_history(channel_id, limit=20):
                    if message.media_group_id == group_id:
                        group_messages.append(message)
                        logger.info(f"Найдено сообщение группы {message.id}")
                    elif message.id < latest_message.id - 50:  # Ограничиваем поиск
                        break
                
                # Сортируем сообщения по ID для правильного порядка
                group_messages.sort(key=lambda x: x.id)
                
                logger.info(f"Найдено {len(group_messages)} сообщений в группе {group_id}")
                
                # Обрабатываем группу медиафайлов
                await process_media_group(group_id, group_messages)
                
                # Обновляем ID последнего обработанного сообщения (берем максимальный ID из группы)
                max_group_id = max(msg.id for msg in group_messages)
                last_processed_messages[channel_id] = max_group_id
            else:
                # Одиночное сообщение - обрабатываем сразу
                await forward_message_to_admin(latest_message)
                
                # Обновляем ID последнего обработанного сообщения
                last_processed_messages[channel_id] = latest_message.id
        else:
            logger.info(f"Канал {channel_id}: новых постов нет (последний: {latest_message.id})")
            
    except Exception as e:
        logger.error(f"Ошибка проверки канала {channel_id}: {e}")

async def forward_message_to_admin(message):
    """Копирует одиночное сообщение в admin_bot"""
    try:
        # Получаем информацию о канале
        chat = await app.get_chat(message.chat.id)
        source_info = f"Channel ID: {chat.id}"
        if chat.username:
            source_info += f" (@{chat.username})"
        if chat.title:
            source_info += f" - {chat.title}"
        
        # Копируем сообщение вместо пересылки
        await message.copy(chat_id=admin_bot_id)
        
        logger.info(f"✅ Скопировал одиночное сообщение {message.id} из {source_info}")
        
    except Exception as e:
        logger.error(f"Ошибка копирования сообщения {message.id}: {e}")

async def monitor_channels():
    """Основная функция мониторинга"""
    logger.info(" Запуск мониторинга каналов...")
    logger.info(f" Мониторинг каналов: {source_channel_ids}")
    logger.info(f"⏰ Интервал проверки: 10 минут")
    
    while True:
        try:
            logger.info("🔍 Начинаю проверку каналов...")
            
            # Проверяем каждый канал
            for channel_id in source_channel_ids:
                await check_channel_for_new_messages(channel_id)
                # Небольшая пауза между каналами
                await asyncio.sleep(2)
            
            logger.info("✅ Проверка завершена, жду 10 минут...")
            
            # Ждем 10 минут (600 секунд)
            await asyncio.sleep(600)
            
        except Exception as e:
            logger.error(f"Ошибка в мониторинге: {e}")
            # Ждем 1 минуту перед повторной попыткой
            await asyncio.sleep(60)

async def main():
    """Главная функция"""
    try:
        await app.start()
        logger.info("✅ User bot запущен")
        logger.info(f" Мониторинг каналов: {source_channel_ids}")
        logger.info(f"🤖 Admin bot ID: {admin_bot_id}")
        
        # Запускаем мониторинг
        await monitor_channels()
        
    except Exception as e:
        logger.error(f"Ошибка запуска: {e}")
    finally:
        await app.stop()

if __name__ == '__main__':
    asyncio.run(main()) 