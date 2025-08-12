from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto, InputMediaVideo, InputMediaDocument
from dotenv import load_dotenv
import os
import logging
import openai
import asyncio
from collections import defaultdict

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('admin_bot.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Загрузка переменных окружения
load_dotenv()

# Параметры подключения для бота
bot_token = os.getenv('BOT_TOKEN')  
api_id = os.getenv('API_ID')
api_hash = os.getenv('API_HASH')
admin_ids = [int(id.strip()) for id in os.getenv('ADMIN_IDS', '').split(',')]  
target_channels = os.getenv('TARGET_CHANNEL_USERNAMES', '').split(',')  # Список целевых каналов
user_bot_id = int(os.getenv('USER_BOT_ID'))  

# Настройка OpenAI (ключ будет передаваться при создании клиента)

# Логируем конфигурацию при запуске
logger.info("=== Bot Configuration ===")
logger.info(f"Bot Token: {bot_token}")
logger.info(f"API ID: {api_id}")
logger.info(f"Admin IDs: {admin_ids}")
logger.info(f"Target Channels: {target_channels}")
logger.info(f"User Bot ID: {user_bot_id}")

# Создание клиента
bot = Client(
    "notification_bot",
    api_id=api_id,
    api_hash=api_hash,
    bot_token=bot_token
)


# Словарь для хранения сообщений, ожидающих одобрения
pending_posts = {}

# Словарь для хранения групп медиафайлов
media_groups = {}

# Словарь для группировки входящих медиафайлов в admin_bot
admin_media_groups = defaultdict(list)
admin_group_timers = {}

async def process_admin_media_group(group_id, messages):
    """
    Обрабатывает группу медиафайлов в admin_bot как единое целое
    """
    try:
        if not messages:
            return
            
        logger.info(f"Processing admin media group {group_id} with {len(messages)} messages")
        
        # Получаем первое сообщение группы
        first_message = messages[0]
        
        # Создаем кнопки для каждого целевого канала
        buttons = [
            [InlineKeyboardButton("📢 Выложить во все каналы", callback_data=f"approve_all_{first_message.id}")]
        ]
        
        for channel in target_channels:
            channel = channel.strip()
            if channel:
                buttons.append([
                    InlineKeyboardButton(f"Выложить в {channel}", callback_data=f"approve_{first_message.id}_{channel}")
                ])
        
        # Добавляем кнопку перефразирования (только для текстовых сообщений)
        if first_message.text or first_message.caption:
            buttons.append([InlineKeyboardButton("🔄 Перефразировать", callback_data=f"paraphrase_{first_message.id}")])
        
        # Добавляем кнопку отклонения
        buttons.append([InlineKeyboardButton("❌ Не выкладывать", callback_data=f"reject_{first_message.id}")])
        
        keyboard = InlineKeyboardMarkup(buttons)

        # Отправляем сообщение всем админам
        for admin_id in admin_ids:
            try:
                logger.info(f"Sending notification to admin {admin_id} for media group {group_id}")
                
                # Проверяем тип сообщения и добавляем соответствующее описание
                message_type = "Новый пост"
                if first_message.voice:
                    message_type = "Новое голосовое сообщение"
                elif first_message.video_note:
                    message_type = "Новое видеосообщение"
                
                # Получаем информацию об источнике из метаданных
                source_info = getattr(first_message, '_source_info', '')
                notification_text = f"⬆️ {message_type} для публикации (группа из {len(messages)} файлов)\nВыберите действие:"
                
                # Пересылаем все сообщения группы
                forwarded_messages = []
                for msg in messages:
                    forwarded = await msg.forward(admin_id)
                    forwarded_messages.append(forwarded)
                
                # Отправляем уведомление с кнопками
                notification = await bot.send_message(
                    chat_id=admin_id,
                    text=notification_text,
                    reply_to_message_id=forwarded_messages[0].id if forwarded_messages else None,
                    reply_markup=keyboard
                )
                
                # Сохраняем информацию о посте
                if str(first_message.id) not in pending_posts:
                    pending_posts[str(first_message.id)] = {
                        'original_message': first_message,
                        'admin_messages': {},
                        'is_media_group': True,
                        'media_group_id': group_id
                    }
                
                # Сохраняем группу медиафайлов для последующей публикации
                media_groups[group_id] = messages
                logger.info(f"Saved admin media group {group_id} with {len(messages)} messages")
                
                pending_posts[str(first_message.id)]['admin_messages'][admin_id] = {
                    'notification': notification,
                    'forwarded': forwarded_messages
                }
                
                logger.info(f"Successfully sent notification to admin {admin_id} for media group {group_id}")
            except Exception as e:
                logger.error(f"Error sending notification to admin {admin_id} for media group {group_id}: {str(e)}", exc_info=True)
                
    except Exception as e:
        logger.error(f"Error processing admin media group {group_id}: {e}")

async def copy_media_group_to_channel(original_message, target_channel):
    """
    Копирует группу медиафайлов в целевой канал
    """
    try:
        logger.info(f"copy_media_group_to_channel called for message {original_message.id}")
        message_id_str = str(original_message.id)
        logger.info(f"Message ID string: {message_id_str}")
        # Проверяем, является ли сообщение частью группы медиафайлов
        if hasattr(original_message, '_is_media_group') and original_message._is_media_group:
            group_id = getattr(original_message, '_media_group_id', None)
            logger.info(f"Message has media group flags: _is_media_group={original_message._is_media_group}, _media_group_id={group_id}")
            
            # Проверяем, является ли это перефразированной группой
            if group_id and isinstance(group_id, str) and group_id.startswith('paraphrased_'):
                logger.info(f"Processing paraphrased media group: {group_id}")
                # Это перефразированная группа, ищем в pending_posts
                if group_id in pending_posts:
                    paraphrased_post_info = pending_posts[group_id]
                    if paraphrased_post_info.get('is_media_group', False):
                        # Получаем group_id из post_info
                        group_id = paraphrased_post_info.get('media_group_id') or paraphrased_post_info.get('paraphrased_group_id')
                    if group_id and group_id in media_groups:
                        # Получаем все сообщения группы
                        group_messages = media_groups[group_id]
                        
                        # Собираем медиафайлы для отправки группой
                        media_files = []
                        # Используем перефразированный текст из сохраненной информации
                        caption = paraphrased_post_info.get('paraphrased_text', "")
                        logger.info(f"Retrieved paraphrased text: '{caption}'")
                        if not caption:
                            # Если перефразированный текст не найден, используем оригинальный
                            caption = original_message.text or original_message.caption or ""
                            logger.info(f"Using original text as fallback: '{caption}'")
                        
                        for msg in group_messages:
                            if msg.photo:
                                media_files.append(('photo', msg.photo.file_id))
                            elif msg.video:
                                media_files.append(('video', msg.video.file_id))
                            elif msg.document:
                                media_files.append(('document', msg.document.file_id))
                        
                        if media_files:
                            if len(media_files) == 1:
                                # Один файл - отправляем обычным способом
                                media_type, file_id = media_files[0]
                                if media_type == 'photo':
                                    return await bot.send_photo(target_channel, file_id, caption=caption)
                                elif media_type == 'video':
                                    return await bot.send_video(target_channel, file_id, caption=caption)
                                elif media_type == 'document':
                                    return await bot.send_document(target_channel, file_id, caption=caption)
                            else:
                                # Несколько файлов - отправляем как группу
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
                                    logger.info(f"Caption in media_group[0] before send (paraphrased): '{media_group[0].caption}'")
                                
                                # Отправляем группу медиафайлов
                                sent_messages = await bot.send_media_group(
                                    target_channel,
                                    media_group
                                )
                                return sent_messages[0] if sent_messages else None
            
            # Обычная группа медиафайлов (не перефразированная)
            elif group_id and group_id in media_groups:
                logger.info(f"Processing regular media group: {group_id}")
                # Получаем все сообщения группы
                group_messages = media_groups[group_id]
                
                # Собираем медиафайлы для отправки группой
                media_files = []
                caption = ""
                
                # Проверяем, является ли это отредактированной группой
                is_edited_group = getattr(original_message, '_is_edited_group', False)
                
                if is_edited_group:
                    # Для отредактированных групп ищем текст в pending_posts
                    for key in pending_posts.keys():
                        if key.startswith('edited_') and pending_posts[key].get('is_media_group', False):
                            post_info = pending_posts[key]
                            if post_info.get('media_group_id') == group_id:
                                caption = post_info.get('edited_text', "")
                                logger.info(f"Found edited text for group {group_id}: '{caption}'")
                                break
                else:
                    # Для обычных групп ищем caption в сообщениях
                    for msg in group_messages:
                        if msg.caption:
                            caption = msg.caption
                            break
                
                for msg in group_messages:
                    if msg.photo:
                        media_files.append(('photo', msg.photo.file_id))
                    elif msg.video:
                        media_files.append(('video', msg.video.file_id))
                    elif msg.document:
                        media_files.append(('document', msg.document.file_id))
                
                if media_files:
                    if len(media_files) == 1:
                        # Один файл - отправляем обычным способом
                        media_type, file_id = media_files[0]
                        if media_type == 'photo':
                            return await bot.send_photo(target_channel, file_id, caption=caption)
                        elif media_type == 'video':
                            return await bot.send_video(target_channel, file_id, caption=caption)
                        elif media_type == 'document':
                            return await bot.send_document(target_channel, file_id, caption=caption)
                    else:
                        # Несколько файлов - отправляем как группу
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
                            logger.info(f"Caption in media_group[0] before send (regular): '{media_group[0].caption}'")
                        
                        # Отправляем группу медиафайлов
                        sent_messages = await bot.send_media_group(
                            target_channel,
                            media_group
                        )
                        return sent_messages[0] if sent_messages else None
        
        # Проверяем, есть ли информация о группе медиафайлов в pending_posts
        message_id_str = str(original_message.id)
        logger.info(f"Checking pending_posts for message_id: {message_id_str}")
        logger.info(f"Available keys in pending_posts: {list(pending_posts.keys())}")
        
        # Проверяем, является ли это перефразированным сообщением
        paraphrased_key = None
        for key in pending_posts.keys():
            if key.startswith('paraphrased_'):
                # Проверяем разные форматы ключей
                if key == f"paraphrased_{message_id_str}" or key.endswith(f"_{message_id_str}"):
                    paraphrased_key = key
                    break
        
        if paraphrased_key:
            # Это перефразированное сообщение
            post_info = pending_posts[paraphrased_key]
            logger.info(f"Found paraphrased post_info: {post_info}")
            
            # Для перефразированных сообщений используем сохраненный текст
            caption = post_info.get('paraphrased_text', "")
            if not caption:
                caption = original_message.text or original_message.caption or ""
            
            # Проверяем, есть ли медиафайлы в оригинальном сообщении
            if original_message.photo:
                return await bot.send_photo(target_channel, original_message.photo.file_id, caption=caption)
            elif original_message.video:
                return await bot.send_video(target_channel, original_message.video.file_id, caption=caption)
            elif original_message.document:
                return await bot.send_document(target_channel, original_message.document.file_id, caption=caption)
            elif original_message.text:
                return await bot.send_message(target_channel, caption)
        
        # Проверяем, является ли это отредактированным сообщением
        edited_key = None
        for key in pending_posts.keys():
            if key.startswith('edited_short_'):
                # Проверяем, содержит ли ключ message_id_str
                if message_id_str in key:
                    edited_key = key
                    break
        
        if edited_key:
            # Это отредактированное сообщение
            post_info = pending_posts[edited_key]
            logger.info(f"Found edited post_info: {post_info}")
            
            # Для отредактированных сообщений используем сохраненный текст
            caption = post_info.get('edited_text', "")
            if not caption:
                caption = original_message.text or original_message.caption or ""
            
            # Проверяем, есть ли медиафайлы в оригинальном сообщении
            if original_message.photo:
                return await bot.send_photo(target_channel, original_message.photo.file_id, caption=caption)
            elif original_message.video:
                return await bot.send_video(target_channel, original_message.video.file_id, caption=caption)
            elif original_message.document:
                return await bot.send_document(target_channel, original_message.document.file_id, caption=caption)
            elif original_message.text:
                return await bot.send_message(target_channel, caption)
        
        elif message_id_str in pending_posts:
            post_info = pending_posts[message_id_str]
            logger.info(f"Found post_info: {post_info}")
            if post_info.get('is_media_group', False):
                # Получаем group_id из post_info
                group_id = post_info.get('media_group_id')
                logger.info(f"Found media group info for message {message_id_str}, group_id: {group_id}")
                if group_id and group_id in media_groups:
                    # Получаем все сообщения группы
                    group_messages = media_groups[group_id]
                    
                    # Собираем медиафайлы для отправки группой
                    media_files = []
                    caption = ""
                    
                    # Для обычных сообщений ищем caption в группе
                    for msg in group_messages:
                        if msg.caption:
                            caption = msg.caption
                            break
                    
                    for msg in group_messages:
                        if msg.photo:
                            media_files.append(('photo', msg.photo.file_id))
                        elif msg.video:
                            media_files.append(('video', msg.video.file_id))
                        elif msg.document:
                            media_files.append(('document', msg.document.file_id))
                    
                    if media_files:
                        if len(media_files) == 1:
                            # Один файл - отправляем обычным способом
                            media_type, file_id = media_files[0]
                            if media_type == 'photo':
                                return await bot.send_photo(target_channel, file_id, caption=caption)
                            elif media_type == 'video':
                                return await bot.send_video(target_channel, file_id, caption=caption)
                            elif media_type == 'document':
                                return await bot.send_document(target_channel, file_id, caption=caption)
                        else:
                            # Несколько файлов - отправляем как группу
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
                                logger.info(f"Caption in media_group[0] before send (second): '{media_group[0].caption}'")
                            
                            # Отправляем группу медиафайлов
                            sent_messages = await bot.send_media_group(
                                target_channel,
                                media_group
                            )
                            return sent_messages[0] if sent_messages else None
        
        # Проверяем, есть ли информация о перефразированной группе медиафайлов
        if message_id_str.startswith('paraphrased_'):
            logger.info(f"Processing paraphrased message: {message_id_str}")
            # Проверяем, есть ли информация о перефразированной группе в pending_posts
            if message_id_str in pending_posts:
                paraphrased_post_info = pending_posts[message_id_str]
                if paraphrased_post_info.get('is_media_group', False):
                    # Получаем group_id из post_info
                    group_id = paraphrased_post_info.get('media_group_id') or paraphrased_post_info.get('paraphrased_group_id')
                    logger.info(f"Found paraphrased media group info for message {message_id_str}, group_id: {group_id}")
                    if group_id and group_id in media_groups:
                        logger.info(f"Found {len(media_groups[group_id])} messages in media group {group_id}")
                        # Получаем все сообщения группы
                        group_messages = media_groups[group_id]
                        
                        # Собираем медиафайлы для отправки группой
                        media_files = []
                        # Используем перефразированный текст из сохраненной информации
                        caption = paraphrased_post_info.get('paraphrased_text', "")
                        logger.info(f"Retrieved paraphrased text: '{caption}'")
                        if not caption:
                            # Если перефразированный текст не найден, используем оригинальный
                            caption = original_message.text or original_message.caption or ""
                            logger.info(f"Using original text as fallback: '{caption}'")
                        
                        for msg in group_messages:
                            if msg.photo:
                                media_files.append(('photo', msg.photo.file_id))
                            elif msg.video:
                                media_files.append(('video', msg.video.file_id))
                            elif msg.document:
                                media_files.append(('document', msg.document.file_id))
                        
                        if media_files:
                            if len(media_files) == 1:
                                # Один файл - отправляем обычным способом
                                media_type, file_id = media_files[0]
                                if media_type == 'photo':
                                    return await bot.send_photo(target_channel, file_id, caption=caption)
                                elif media_type == 'video':
                                    return await bot.send_video(target_channel, file_id, caption=caption)
                                elif media_type == 'document':
                                    return await bot.send_document(target_channel, file_id, caption=caption)
                            else:
                                # Несколько файлов - отправляем как группу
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
                                    logger.info(f"Caption in media_group[0] before send: '{media_group[0].caption}'")
                                
                                # Отправляем группу медиафайлов
                                sent_messages = await bot.send_media_group(
                                    target_channel,
                                    media_group
                                )
                                return sent_messages[0] if sent_messages else None
            else:
                # Если нет информации в pending_posts, пробуем найти оригинальную группу
                original_message_id = message_id_str.replace('paraphrased_', '')
                if original_message_id in pending_posts:
                    original_post_info = pending_posts[original_message_id]
                    if original_post_info.get('is_media_group', False):
                        # Получаем group_id из post_info
                        group_id = original_post_info.get('media_group_id')
                        if group_id and group_id in media_groups:
                            # Получаем все сообщения группы
                            group_messages = media_groups[group_id]
                            
                            # Собираем медиафайлы для отправки группой
                            media_files = []
                            caption = original_message.text or original_message.caption or ""
                            
                            for msg in group_messages:
                                if msg.photo:
                                    media_files.append(('photo', msg.photo.file_id))
                                elif msg.video:
                                    media_files.append(('video', msg.video.file_id))
                                elif msg.document:
                                    media_files.append(('document', msg.document.file_id))
                            
                            if media_files:
                                if len(media_files) == 1:
                                    # Один файл - отправляем обычным способом
                                    media_type, file_id = media_files[0]
                                    if media_type == 'photo':
                                        return await bot.send_photo(target_channel, file_id, caption=caption)
                                    elif media_type == 'video':
                                        return await bot.send_video(target_channel, file_id, caption=caption)
                                    elif media_type == 'document':
                                        return await bot.send_document(target_channel, file_id, caption=caption)
                                else:
                                    # Несколько файлов - отправляем как группу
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
                                        logger.info(f"Caption in media_group[0] before send (third): '{media_group[0].caption}'")
                                    
                                    # Отправляем группу медиафайлов
                                    sent_messages = await bot.send_media_group(
                                        target_channel,
                                        media_group
                                    )
                                    return sent_messages[0] if sent_messages else None
        

        
        # Если это не группа медиафайлов, используем обычное копирование
        return await original_message.copy(target_channel)
        
    except Exception as e:
        logger.error(f"Error copying media group to channel {target_channel}: {e}")
        # В случае ошибки пробуем обычное копирование
        return await original_message.copy(target_channel)

async def handle_edit_text(client, message, user_id):
    """Обработка текста для редактирования поста"""
    try:
        edit_state = bot.edit_states[user_id]
        original_message = edit_state['original_message']
        post_info = edit_state['post_info']
        new_text = message.text
        
        logger.info(f"Processing edited text for user {user_id}: {new_text[:50]}...")
        
        # Создаем новое сообщение с отредактированным текстом
        edited_message = None
        
        # Проверяем, является ли это группой медиафайлов
        is_media_group = post_info.get('is_media_group', False)
        media_group_id = post_info.get('media_group_id')
        
        if is_media_group and media_group_id and media_group_id in media_groups:
            # Если это группа медиафайлов, отправляем всю группу с новым текстом
            group_messages = media_groups[media_group_id]
            logger.info(f"Processing edited media group {media_group_id} with {len(group_messages)} messages")
            
            # Создаем группу медиафайлов с новым текстом
            media_group = []
            caption_added = False
            
            for msg in group_messages:
                if msg.photo:
                    if not caption_added and new_text:
                        media_group.append(InputMediaPhoto(msg.photo.file_id, caption=new_text))
                        caption_added = True
                    else:
                        media_group.append(InputMediaPhoto(msg.photo.file_id))
                elif msg.video:
                    if not caption_added and new_text:
                        media_group.append(InputMediaVideo(msg.video.file_id, caption=new_text))
                        caption_added = True
                    else:
                        media_group.append(InputMediaVideo(msg.video.file_id))
                elif msg.document:
                    if not caption_added and new_text:
                        media_group.append(InputMediaDocument(msg.document.file_id, caption=new_text))
                        caption_added = True
                    else:
                        media_group.append(InputMediaDocument(msg.document.file_id))
            
            if media_group:
                sent_messages = await bot.send_media_group(
                    chat_id=user_id,
                    media=media_group
                )
                edited_message = sent_messages[0] if sent_messages else None
                
                # Добавляем флаги для правильной обработки группы медиафайлов
                if edited_message:
                    edited_message._is_media_group = True
                    edited_message._media_group_id = media_group_id
                    # Также сохраняем информацию о том, что это отредактированная группа
                    edited_message._is_edited_group = True
            else:
                # Если не удалось создать группу, отправляем текстовое сообщение
                edited_message = await bot.send_message(
                    chat_id=user_id,
                    text=new_text
                )
        else:
            # Одиночное сообщение
            if original_message.photo:
                edited_message = await bot.send_photo(
                    chat_id=user_id,
                    photo=original_message.photo.file_id,
                    caption=new_text
                )
            elif original_message.video:
                edited_message = await bot.send_video(
                    chat_id=user_id,
                    video=original_message.video.file_id,
                    caption=new_text
                )
            elif original_message.document:
                edited_message = await bot.send_document(
                    chat_id=user_id,
                    document=original_message.document.file_id,
                    caption=new_text
                )
            else:
                # Если нет медиафайлов, отправляем только текст
                edited_message = await bot.send_message(
                    chat_id=user_id,
                    text=new_text
                )
        
        # Создаем уникальный ключ для отредактированного сообщения
        edited_key = f"edited_{user_id}_{int(asyncio.get_event_loop().time())}"
        # Создаем короткий идентификатор для callback_data
        short_id = str(int(asyncio.get_event_loop().time()) % 1000000)  # Используем только последние 6 цифр
        
        # Создаем кнопки для отредактированного сообщения
        edited_buttons = [
            [InlineKeyboardButton("📢 Выложить во все каналы", callback_data=f"approve_all_edited_{short_id}")]
        ]
        
        for channel in target_channels:
            channel = channel.strip()
            if channel:
                edited_buttons.append([
                    InlineKeyboardButton(f"Выложить в {channel}", callback_data=f"approve_edited_{short_id}_{channel}")
                ])
        
        edited_buttons.append([InlineKeyboardButton("❌ Не выкладывать", callback_data=f"reject_edited_{short_id}")])
        
        edited_keyboard = InlineKeyboardMarkup(edited_buttons)
        
        # Отправляем отредактированное сообщение с кнопками
        notification_message = await bot.send_message(
            chat_id=user_id,
            text="✏️ Отредактированная версия. Выберите действие:",
            reply_to_message_id=edited_message.id,
            reply_markup=edited_keyboard
        )
        
        # Сохраняем информацию об отредактированном сообщении
        edited_post_info = {
            'original_message': edited_message,
            'admin_messages': {user_id: {'notification': notification_message, 'forwarded': edited_message}},
            'is_edited': True,
            'original_post_info': post_info,
            'edited_text': new_text,
            'short_id': short_id  # Сохраняем короткий ID для поиска
        }
        
        # Если это была группа медиафайлов, сохраняем эту информацию
        if is_media_group and media_group_id:
            edited_post_info['is_media_group'] = True
            edited_post_info['media_group_id'] = media_group_id
        
        # Сохраняем в pending_posts с уникальным ключом
        pending_posts[edited_key] = edited_post_info
        
        # Также сохраняем по короткому ID для быстрого поиска
        pending_posts[f"edited_short_{short_id}"] = edited_post_info
        
        # Очищаем состояние редактирования
        del bot.edit_states[user_id]
        
        await bot.send_message(
            chat_id=user_id,
            text="✅ Пост отредактирован! Выберите действие выше."
        )
        
        logger.info(f"Successfully created edited post for user {user_id}")
        
    except Exception as e:
        logger.error(f"Error handling edit text: {e}", exc_info=True)
        await bot.send_message(
            chat_id=user_id,
            text=f"❌ Произошла ошибка при обработке отредактированного текста: {str(e)}"
        )
        # Очищаем состояние редактирования в случае ошибки
        if user_id in bot.edit_states:
            del bot.edit_states[user_id]

async def paraphrase_text(text):
    """
    Перефразирует текст с помощью ChatGPT API
    """
    try:
        if not text or text.strip() == "":
            logger.warning("Empty text provided for paraphrasing")
            return None
            
        client = openai.OpenAI(
            api_key=os.getenv('OPENAI_API_KEY'),
            timeout=120.0  # Увеличиваем до 2 минут
        )
        
        response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=[
                {
                    "role": "system",
                    "content": """Ты помощник для перефразирования текста. 
                    
ПРАВИЛА ПЕРЕФРАЗИРОВАНИЯ:
1. Сохрани структуру и логику исходного текста
2. Используй другие слова и выражения, но сохрани смысл
3. Сохрани все важные детали, факты и цифры
4. Сохрани стиль и тон сообщения
5. Не добавляй новую информацию
6. Сократи текст до 900 символов, сохранив ВСЕ ключевые детали
7. Если текст длинный, выдели самое важное и передай основную мысль
8. Используй более краткие формулировки, но не теряй смысл

ВАЖНО: 
- Результат должен быть не более 900 символов
- НЕ пиши "К сожалению, текст для перефразирования отсутствует"
- Всегда перефразируй предоставленный текст
- Если текст короткий, просто перефразируй его без сокращения
"""
                },
                {
                    "role": "user",
                    "content": f"Перефразируй этот текст, сохранив ВСЕ важные детали и смысл:\n\n{text}"
                }
            ],
            max_tokens=2000,
            temperature=0.6
        )
        
        paraphrased_text = response.choices[0].message.content.strip()
        
        # Проверяем, что результат не содержит сообщения об ошибке
        if "к сожалению" in paraphrased_text.lower() or "отсутствует" in paraphrased_text.lower():
            logger.warning(f"OpenAI returned error message instead of paraphrased text: {paraphrased_text}")
            return None
            
        # Дополнительная проверка длины
        if len(paraphrased_text) > 900:
            paraphrased_text = paraphrased_text[:897] + "..."
        
        logger.info(f"Successfully paraphrased text: {text[:50]}... -> {paraphrased_text[:50]}... (length: {len(paraphrased_text)})")
        return paraphrased_text
        
    except Exception as e:
        logger.error(f"Error paraphrasing text: {str(e)}")
        return None

@bot.on_message(filters.command("start"))
async def start_command(client, message):
    """Обработчик команды /start"""
    try:
        user_id = message.from_user.id
        logger.info(f"Received /start command from user {user_id}")
        
        if user_id in admin_ids:
            channels_list = "\n".join([f"• {channel}" for channel in target_channels])
            await message.reply(
                f"Привет! Я бот для модерации постов. Вы являетесь администратором.\n\n"
                f"Целевые каналы для публикации:\n{channels_list}"
            )
        else:
            await message.reply("Привет! Я бот для модерации постов.")
            
    except Exception as e:
        logger.error(f"Error in start_command: {str(e)}", exc_info=True)

@bot.on_message(~filters.command("start"))
async def handle_new_post(client, message):
    """Обработка входящих сообщений от user_bot и текста для редактирования"""
    try:
        # Проверяем, что сообщение имеет отправителя
        if not message.from_user:
            logger.warning("Received message without sender, ignoring")
            return
            
        user_id = message.from_user.id
        logger.info(f"Received message from user {user_id}")
        
        # Проверяем, находится ли пользователь в состоянии редактирования
        if hasattr(bot, 'edit_states') and user_id in bot.edit_states:
            # Обработка текста для редактирования
            if message.text:
                await handle_edit_text(client, message, user_id)
                return
            else:
                await bot.send_message(
                    chat_id=user_id,
                    text="❌ Пожалуйста, отправьте только текст для редактирования поста."
                )
                return
        
        # Обработка сообщений от юзер-бота
        if user_id == user_bot_id:
            # Проверяем, является ли сообщение частью группы медиафайлов
            if message.media_group_id:
                group_id = message.media_group_id
                
                # Добавляем сообщение в группу
                admin_media_groups[group_id].append(message)
                
                # Устанавливаем таймер для обработки группы
                if group_id in admin_group_timers:
                    admin_group_timers[group_id].cancel()
                
                # Создаем новый таймер (ждем 2 секунды для сбора всех файлов группы)
                timer = asyncio.create_task(asyncio.sleep(2))
                admin_group_timers[group_id] = timer
                
                async def process_admin_group_after_delay():
                    await timer
                    if group_id in admin_media_groups:
                        messages = admin_media_groups[group_id]
                        await process_admin_media_group(group_id, messages)
                        # Очищаем группу после обработки
                        if group_id in admin_media_groups:
                            del admin_media_groups[group_id]
                        if group_id in admin_group_timers:
                            del admin_group_timers[group_id]
                
                asyncio.create_task(process_admin_group_after_delay())
                return

            # Обработка одиночных сообщений (не часть группы)
            # Создаем кнопки для каждого целевого канала
            buttons = [
                [InlineKeyboardButton("📢 Выложить во все каналы", callback_data=f"approve_all_{message.id}")]
            ]
            
            for channel in target_channels:
                channel = channel.strip()
                if channel:
                    buttons.append([
                        InlineKeyboardButton(f"Выложить в {channel}", callback_data=f"approve_{message.id}_{channel}")
                    ])
            
            # Добавляем кнопку перефразирования (только для текстовых сообщений)
            if message.text or message.caption:
                buttons.append([InlineKeyboardButton("🔄 Перефразировать", callback_data=f"paraphrase_{message.id}")])
            
            # Добавляем кнопку отклонения
            buttons.append([InlineKeyboardButton("❌ Не выкладывать", callback_data=f"reject_{message.id}")])
            
            keyboard = InlineKeyboardMarkup(buttons)

            # Отправляем сообщение всем админам
            for admin_id in admin_ids:
                try:
                    logger.info(f"Sending notification to admin {admin_id}")
                    
                    # Проверяем тип сообщения и добавляем соответствующее описание
                    message_type = "Новый пост"
                    if message.voice:
                        message_type = "Новое голосовое сообщение"
                    elif message.video_note:
                        message_type = "Новое видеосообщение"
                    
                    # Получаем информацию об источнике из метаданных
                    source_info = getattr(message, '_source_info', '')
                    notification_text = f"⬆️ {message_type} для публикации\nВыберите действие:"
                    
                    # Пересылаем оригинальное сообщение
                    forwarded = await message.forward(admin_id)
                    
                    # Отправляем уведомление с кнопками
                    notification = await bot.send_message(
                        chat_id=admin_id,
                        text=notification_text,
                        reply_to_message_id=forwarded.id,
                        reply_markup=keyboard
                    )
                    
                    # Сохраняем информацию о посте
                    if str(message.id) not in pending_posts:
                        pending_posts[str(message.id)] = {
                            'original_message': message,
                            'admin_messages': {}
                        }
                    
                    # Если это группа медиафайлов, сохраняем её
                    if hasattr(message, '_is_media_group') and message._is_media_group:
                        group_id = getattr(message, '_media_group_id', None)
                        if group_id:
                            pending_posts[str(message.id)]['is_media_group'] = True
                            pending_posts[str(message.id)]['media_group_id'] = group_id
                            logger.info(f"Saved media group info for message {message.id} with group_id {group_id}")
                    
                    pending_posts[str(message.id)]['admin_messages'][admin_id] = {
                        'notification': notification,
                        'forwarded': forwarded
                    }
                    
                    logger.info(f"Successfully sent notification to admin {admin_id}")
                except Exception as e:
                    logger.error(f"Error sending notification to admin {admin_id}: {str(e)}", exc_info=True)
        else:
            logger.info(f"Message from non-user-bot {user_id}, ignoring")
            
    except Exception as e:
        logger.error(f"Error in handle_new_post: {str(e)}", exc_info=True)

@bot.on_callback_query()
async def handle_callback(client, callback_query: CallbackQuery):
    """Обработка нажатий на инлайн-кнопки"""
    try:
        # Проверяем, является ли пользователь админом
        if callback_query.from_user.id not in admin_ids:
            try:
                await callback_query.answer("У вас нет прав для выполнения этого действия", show_alert=True)
            except Exception as e:
                logger.warning(f"Failed to answer callback query: {e}")
            return

        data_parts = callback_query.data.split('_')
        action = data_parts[0]
        
        # Обработка различных типов callback_data
        if action == "approve":
            if data_parts[1] == "all":
                # Проверяем, является ли это перефразированным или отредактированным сообщением
                if len(data_parts) > 2 and data_parts[2] == "paraphrased":
                    message_id = f"paraphrased_{data_parts[3]}"
                elif len(data_parts) > 2 and data_parts[2] == "edited":
                    message_id = f"edited_short_{data_parts[3]}"
                else:
                    message_id = data_parts[2]
                target_channel = None
            elif data_parts[1] == "paraphrased":
                # Обработка кнопки "Выложить в конкретный канал" для перефразированного сообщения
                message_id = f"paraphrased_{data_parts[2]}"
                target_channel = data_parts[3] if len(data_parts) > 3 else None
            elif data_parts[1] == "edited":
                # Обработка кнопки "Выложить в конкретный канал" для отредактированного сообщения
                message_id = f"edited_short_{data_parts[2]}"
                target_channel = data_parts[3] if len(data_parts) > 3 else None
            else:
                message_id = data_parts[1]
                target_channel = data_parts[2] if len(data_parts) > 2 else None
        elif action == "paraphrase":
            message_id = data_parts[1]
            target_channel = None
        elif action == "edit":
            if data_parts[1] == "paraphrased":
                message_id = f"paraphrased_{data_parts[2]}"
            else:
                message_id = data_parts[1]
            target_channel = None
        elif action == "reject":
            if data_parts[1] == "paraphrased":
                message_id = f"paraphrased_{data_parts[2]}"
            elif data_parts[1] == "edited":
                message_id = f"edited_short_{data_parts[2]}"
            else:
                message_id = data_parts[1]
            target_channel = None
        else:
            message_id = data_parts[1]
            target_channel = data_parts[2] if len(data_parts) > 2 else None
        
        post_info = pending_posts.get(message_id)
        
        if not post_info:
            await callback_query.answer("Это сообщение больше не доступно", show_alert=True)
            return

        if action == "paraphrase":
            try:
                # Сразу отвечаем на callback query
                await callback_query.answer("Перефразирую текст...", show_alert=False)
                
                original_message = post_info['original_message']
                
                # Получаем текст для перефразирования
                text_to_paraphrase = original_message.text or original_message.caption or ""
                
                if not text_to_paraphrase:
                    await bot.send_message(
                        callback_query.from_user.id,
                        "Нет текста для перефразирования"
                    )
                    return
                
                # Перефразируем текст
                paraphrased_text = await paraphrase_text(text_to_paraphrase)
                
                if not paraphrased_text:
                    await bot.send_message(
                        callback_query.from_user.id,
                        "Ошибка при перефразировании. Попробуйте еще раз."
                    )
                    return
                
                # Создаем новое сообщение с перефразированным текстом
                try:
                    # Проверяем, является ли это группой медиафайлов
                    is_media_group = post_info.get('is_media_group', False)
                    media_group_id = post_info.get('media_group_id')
                    
                    if is_media_group and media_group_id and media_group_id in media_groups:
                        # Если это группа медиафайлов, получаем все сообщения группы
                        group_messages = media_groups[media_group_id]
                        logger.info(f"Processing paraphrased media group {media_group_id} with {len(group_messages)} messages")
                        
                        # Отправляем всю группу с перефразированным текстом
                        media_group = []
                        caption_added = False
                        
                        for msg in group_messages:
                            if msg.photo:
                                if not caption_added and paraphrased_text:
                                    media_group.append(InputMediaPhoto(msg.photo.file_id, caption=paraphrased_text))
                                    caption_added = True
                                else:
                                    media_group.append(InputMediaPhoto(msg.photo.file_id))
                            elif msg.video:
                                if not caption_added and paraphrased_text:
                                    media_group.append(InputMediaVideo(msg.video.file_id, caption=paraphrased_text))
                                    caption_added = True
                                else:
                                    media_group.append(InputMediaVideo(msg.video.file_id))
                            elif msg.document:
                                if not caption_added and paraphrased_text:
                                    media_group.append(InputMediaDocument(msg.document.file_id, caption=paraphrased_text))
                                    caption_added = True
                                else:
                                    media_group.append(InputMediaDocument(msg.document.file_id))
                        
                        logger.info(f"Created media group with {len(media_group)} files for paraphrased text")
                        if media_group:
                            sent_messages = await bot.send_media_group(
                                chat_id=callback_query.from_user.id,
                                media=media_group
                            )
                            paraphrased_message = sent_messages[0] if sent_messages else None
                            
                            # Добавляем флаги для правильной обработки группы медиафайлов
                            if paraphrased_message:
                                paraphrased_message._is_media_group = True
                                paraphrased_message._media_group_id = f"paraphrased_{message_id}"
                        else:
                            # Если не удалось создать группу, отправляем текстовое сообщение
                            paraphrased_message = await bot.send_message(
                                chat_id=callback_query.from_user.id,
                                text=paraphrased_text
                            )
                    else:
                        # Одиночное сообщение
                        if original_message.text:
                            # Если это текстовое сообщение
                            paraphrased_message = await bot.send_message(
                                chat_id=callback_query.from_user.id,
                                text=paraphrased_text
                            )
                        else:
                            # Если это медиа с подписью, проверяем длину текста
                            if len(paraphrased_text) <= 1024:
                                # Короткий текст - отправляем как подпись к медиа
                                if original_message.photo:
                                    paraphrased_message = await bot.send_photo(
                                        chat_id=callback_query.from_user.id,
                                        photo=original_message.photo.file_id,
                                        caption=paraphrased_text
                                    )
                                elif original_message.video:
                                    paraphrased_message = await bot.send_video(
                                        chat_id=callback_query.from_user.id,
                                        video=original_message.video.file_id,
                                        caption=paraphrased_text
                                    )
                                elif original_message.document:
                                    paraphrased_message = await bot.send_document(
                                        chat_id=callback_query.from_user.id,
                                        document=original_message.document.file_id,
                                        caption=paraphrased_text
                                    )
                                else:
                                    paraphrased_message = await bot.send_message(
                                        chat_id=callback_query.from_user.id,
                                        text=paraphrased_text
                                    )
                            else:
                                # Длинный текст - отправляем медиа без подписи + текст отдельно
                                if original_message.photo:
                                    paraphrased_message = await bot.send_photo(
                                        chat_id=callback_query.from_user.id,
                                        photo=original_message.photo.file_id
                                    )
                                elif original_message.video:
                                    paraphrased_message = await bot.send_video(
                                        chat_id=callback_query.from_user.id,
                                        video=original_message.video.file_id
                                    )
                                elif original_message.document:
                                    paraphrased_message = await bot.send_document(
                                        chat_id=callback_query.from_user.id,
                                        document=original_message.document.file_id
                                    )
                                else:
                                    paraphrased_message = await bot.send_message(
                                        chat_id=callback_query.from_user.id,
                                        text=paraphrased_text
                                    )
                                
                                # Отправляем перефразированный текст отдельным сообщением
                                await bot.send_message(
                                    chat_id=callback_query.from_user.id,
                                    text=f"🔄 Перефразированный текст:\n\n{paraphrased_text}"
                                )
                except Exception as media_error:
                    # Если не удалось отправить медиа с подписью, отправляем медиа без подписи + текст отдельно
                    logger.warning(f"Failed to send media with caption: {media_error}")
                    
                    if original_message.photo:
                        paraphrased_message = await bot.send_photo(
                            chat_id=callback_query.from_user.id,
                            photo=original_message.photo.file_id
                        )
                    elif original_message.video:
                        paraphrased_message = await bot.send_video(
                            chat_id=callback_query.from_user.id,
                            video=original_message.video.file_id
                        )
                    elif original_message.document:
                        paraphrased_message = await bot.send_document(
                            chat_id=callback_query.from_user.id,
                            document=original_message.document.file_id
                        )
                    else:
                        paraphrased_message = await bot.send_message(
                            chat_id=callback_query.from_user.id,
                            text=paraphrased_text
                        )
                    
                    # Отправляем перефразированный текст отдельным сообщением
                    await bot.send_message(
                        chat_id=callback_query.from_user.id,
                        text=f"🔄 Перефразированный текст:\n\n{paraphrased_text}"
                    )
                
                # Создаем кнопки для перефразированного сообщения
                paraphrased_buttons = [
                    [InlineKeyboardButton("📢 Выложить во все каналы", callback_data=f"approve_all_paraphrased_{message_id}")]
                ]
                
                for channel in target_channels:
                    channel = channel.strip()
                    if channel:
                        paraphrased_buttons.append([
                            InlineKeyboardButton(f"Выложить в {channel}", callback_data=f"approve_paraphrased_{message_id}_{channel}")
                        ])
                
                paraphrased_buttons.append([
                    InlineKeyboardButton("✏️ Редактировать пост", callback_data=f"edit_paraphrased_{message_id}")
                ])
                paraphrased_buttons.append([InlineKeyboardButton("❌ Не выкладывать", callback_data=f"reject_paraphrased_{message_id}")])
                
                paraphrased_keyboard = InlineKeyboardMarkup(paraphrased_buttons)
                
                # Отправляем перефразированное сообщение с кнопками
                notification_message = await bot.send_message(
                    chat_id=callback_query.from_user.id,
                    text="🔄 Перефразированная версия. Выберите действие:",
                    reply_to_message_id=paraphrased_message.id,
                    reply_markup=paraphrased_keyboard
                )
                
                # Сохраняем информацию о перефразированном сообщении
                paraphrased_post_info = {
                    'original_message': paraphrased_message,
                    'admin_messages': {callback_query.from_user.id: {'notification': notification_message, 'forwarded': paraphrased_message}},
                    'is_paraphrased': True,
                    'original_post_id': message_id
                }
                
                # Если это была группа медиафайлов, сохраняем эту информацию
                if is_media_group and media_group_id and media_group_id in media_groups:
                    paraphrased_post_info['is_media_group'] = True
                    paraphrased_post_info['paraphrased_text'] = paraphrased_text  # Сохраняем перефразированный текст
                    logger.info(f"Saving paraphrased text: '{paraphrased_text}'")
                    
                    # Получаем group_id из оригинального поста
                    original_group_id = post_info.get('media_group_id')
                    if original_group_id:
                        paraphrased_post_info['media_group_id'] = original_group_id
                        # Также сохраняем группу в media_groups для совместимости
                        paraphrased_group_id = f"paraphrased_{message_id}"
                        group_messages = media_groups[original_group_id]
                        media_groups[paraphrased_group_id] = group_messages
                        paraphrased_post_info['paraphrased_group_id'] = paraphrased_group_id
                        logger.info(f"Saved paraphrased media group {paraphrased_group_id} with {len(group_messages)} messages")
                
                pending_posts[f"paraphrased_{message_id}"] = paraphrased_post_info
                
                await callback_query.answer("Перефразирование завершено!", show_alert=True)
                
            except Exception as e:
                error_msg = str(e)
                logger.error(f"Error in paraphrase action: {error_msg}", exc_info=True)
                try:
                    await bot.send_message(
                        callback_query.from_user.id,
                        f"Произошла ошибка при перефразировании: {error_msg}"
                    )
                except Exception as send_error:
                    logger.warning(f"Failed to send error message: {send_error}")
                return
                
        elif action == "edit":
            try:
                original_message = post_info['original_message']
                
                # Проверяем, является ли это перефразированным или отредактированным сообщением
                is_paraphrased = post_info.get('is_paraphrased', False)
                is_edited = post_info.get('is_edited', False)
                
                if is_paraphrased:
                    # Сохраняем состояние редактирования
                    edit_state = {
                        'user_id': callback_query.from_user.id,
                        'original_message': original_message,
                        'post_info': post_info,
                        'is_paraphrased': True,
                        'original_post_id': post_info.get('original_post_id')
                    }
                    
                    # Сохраняем в глобальный словарь состояний редактирования
                    if not hasattr(bot, 'edit_states'):
                        bot.edit_states = {}
                    bot.edit_states[callback_query.from_user.id] = edit_state
                    
                    # Отправляем сообщение с просьбой прислать новый текст
                    await bot.send_message(
                        chat_id=callback_query.from_user.id,
                        text="✏️ Пришлите мне текст отредактированного поста.\n\n"
                             "💡 Если в оригинальном посте были медиафайлы, они будут сохранены.\n"
                             "📝 Просто отправьте новый текст сообщением."
                    )
                    
                    await callback_query.answer("Ожидаю новый текст...", show_alert=False)
                else:
                    await callback_query.answer("Редактирование доступно только для перефразированных постов", show_alert=True)
                    
            except Exception as e:
                error_msg = str(e)
                logger.error(f"Error in edit action: {error_msg}", exc_info=True)
                await callback_query.answer("Произошла ошибка при редактировании", show_alert=True)
                await bot.send_message(
                    callback_query.from_user.id,
                    f"Ошибка при редактировании: {error_msg}"
                )
                return
                
        elif action == "approve":
            try:
                original_message = post_info['original_message']
                message_type = "пост"
                
                if original_message.voice:
                    message_type = "голосовое сообщение"
                elif original_message.video_note:
                    message_type = "видеосообщение"
                
                # Проверяем, является ли это перефразированным или отредактированным сообщением
                is_paraphrased = post_info.get('is_paraphrased', False)
                is_edited = post_info.get('is_edited', False)
                
                if data_parts[1] == "all":
                    # Публикуем во все каналы
                    successful_channels = []
                    failed_channels = []
                    
                    for channel in target_channels:
                        channel = channel.strip()
                        if not channel:
                            continue
                            
                        try:
                            # Проверяем длину текста перед отправкой
                            text_to_send = original_message.text or original_message.caption or ""
                            
                            if text_to_send and len(text_to_send) > 1024:
                                # Длинный текст - отправляем медиа без подписи + текст отдельно
                                try:
                                    if original_message.photo:
                                        await bot.send_photo(channel, original_message.photo.file_id)
                                    elif original_message.video:
                                        await bot.send_video(channel, original_message.video.file_id)
                                    elif original_message.document:
                                        await bot.send_document(channel, original_message.document.file_id)
                                    else:
                                        await bot.send_message(channel, text_to_send)
                                    
                                    # Отправляем текст отдельным сообщением
                                    await bot.send_message(channel, text_to_send)
                                    
                                    successful_channels.append(channel)
                                    logger.info(f"Successfully published {message_type} to channel {channel} with separate text")
                                except Exception as media_error:
                                    logger.error(f"Error sending media with separate text to channel {channel}: {media_error}")
                                    failed_channels.append(channel)
                            else:
                                # Короткий текст или нет текста - отправляем обычным способом
                                channel_post = await copy_media_group_to_channel(original_message, channel)
                                if channel_post:
                                    successful_channels.append(channel)
                                    logger.info(f"Successfully published {message_type} to channel {channel}")
                                else:
                                    failed_channels.append(channel)
                                    logger.error(f"Failed to publish {message_type} to channel {channel}")
                        except Exception as e:
                            failed_channels.append(channel)
                            logger.error(f"Error publishing to channel {channel}: {e}")
                            
                            # Если ошибка связана с длинной подписью, пробуем отправить без подписи
                            if "MEDIA_CAPTION_TOO_LONG" in str(e):
                                try:
                                    if original_message.photo:
                                        await bot.send_photo(channel, original_message.photo.file_id)
                                    elif original_message.video:
                                        await bot.send_video(channel, original_message.video.file_id)
                                    elif original_message.document:
                                        await bot.send_document(channel, original_message.document.file_id)
                                    else:
                                        await bot.send_message(channel, original_message.text or original_message.caption or "")
                                    
                                    successful_channels.append(channel)
                                    logger.info(f"Successfully published {message_type} to channel {channel} without caption")
                                except Exception as retry_error:
                                    logger.error(f"Failed to publish without caption to channel {channel}: {retry_error}")
                    
                    # Формируем сообщение о результатах
                    if is_paraphrased:
                        status_text = "перефразированный "
                    elif is_edited:
                        status_text = "отредактированный "
                    else:
                        status_text = ""
                    result_message = f"✅ {status_text}{message_type.capitalize()} опубликован(о) в каналы:\n"
                    if successful_channels:
                        result_message += "\n".join([f"• {channel}" for channel in successful_channels])
                    else:
                        result_message += "❌ Не удалось опубликовать ни в один канал"
                    
                    if failed_channels:
                        result_message += f"\n\n❌ Не удалось опубликовать в каналы:\n"
                        result_message += "\n".join([f"• {channel}" for channel in failed_channels])
                    
                    # Обновляем сообщения у всех админов
                    for admin_id, messages in post_info['admin_messages'].items():
                        try:
                            if messages['notification']:
                                await messages['notification'].edit_text(result_message)
                        except Exception as e:
                            logger.error(f"Error updating admin {admin_id} message: {str(e)}")
                    
                    await callback_query.answer(
                        "Публикация во все каналы завершена", 
                        show_alert=True
                    )
                    
                    # Удаляем информацию о посте только если есть успешные публикации
                    if successful_channels:
                        del pending_posts[message_id]
                        
                else:
                    # Публикуем в один канал
                    logger.info(f"Attempting to publish message to channel {target_channel}")
                    try:
                        # Проверяем длину текста перед отправкой
                        text_to_send = original_message.text or original_message.caption or ""
                        
                        if text_to_send and len(text_to_send) > 1024:
                            # Длинный текст - отправляем медиа без подписи + текст отдельно
                            try:
                                if original_message.photo:
                                    await bot.send_photo(target_channel, original_message.photo.file_id)
                                elif original_message.video:
                                    await bot.send_video(target_channel, original_message.video.file_id)
                                elif original_message.document:
                                    await bot.send_document(target_channel, original_message.document.file_id)
                                else:
                                    await bot.send_message(target_channel, text_to_send)
                                
                                # Отправляем текст отдельным сообщением
                                await bot.send_message(target_channel, text_to_send)
                                
                                logger.info(f"Successfully published {message_type} to channel {target_channel} with separate text")
                                
                                if is_paraphrased:
                                    status_text = "перефразированный "
                                elif is_edited:
                                    status_text = "отредактированный "
                                else:
                                    status_text = ""
                                # Обновляем сообщения у всех админов
                                for admin_id, messages in post_info['admin_messages'].items():
                                    try:
                                        if messages['notification']:
                                            await messages['notification'].edit_text(
                                                f"✅ {status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel} (текст отдельно)"
                                            )
                                    except Exception as e:
                                        logger.error(f"Error updating admin {admin_id} message: {str(e)}")
                                
                                await callback_query.answer(
                                    f"{status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel} (текст отдельно)", 
                                    show_alert=True
                                )
                                
                                # Удаляем информацию о посте после успешной публикации
                                del pending_posts[message_id]
                                
                            except Exception as media_error:
                                logger.error(f"Error sending media with separate text: {media_error}")
                                raise Exception(f"Не удалось опубликовать {message_type} в канал {target_channel}: {media_error}")
                        else:
                            # Короткий текст или нет текста - отправляем обычным способом
                            channel_post = await copy_media_group_to_channel(original_message, target_channel)
                            
                            if channel_post:
                                logger.info(f"Successfully published {message_type} to channel {target_channel}")
                                
                                if is_paraphrased:
                                    status_text = "перефразированный "
                                elif is_edited:
                                    status_text = "отредактированный "
                                else:
                                    status_text = ""
                                # Обновляем сообщения у всех админов
                                for admin_id, messages in post_info['admin_messages'].items():
                                    try:
                                        if messages['notification']:
                                            await messages['notification'].edit_text(
                                                f"✅ {status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel}"
                                            )
                                    except Exception as e:
                                        logger.error(f"Error updating admin {admin_id} message: {str(e)}")
                                
                                await callback_query.answer(
                                    f"{status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel}", 
                                    show_alert=True
                                )
                                
                                # Удаляем информацию о посте после успешной публикации
                                del pending_posts[message_id]
                            else:
                                raise Exception(f"Не удалось опубликовать {message_type} в канал {target_channel}")
                    except Exception as copy_error:
                        # Если ошибка связана с длинной подписью, пробуем отправить без подписи
                        if "MEDIA_CAPTION_TOO_LONG" in str(copy_error):
                            try:
                                if original_message.photo:
                                    await bot.send_photo(target_channel, original_message.photo.file_id)
                                elif original_message.video:
                                    await bot.send_video(target_channel, original_message.video.file_id)
                                elif original_message.document:
                                    await bot.send_document(target_channel, original_message.document.file_id)
                                else:
                                    await bot.send_message(target_channel, original_message.text or original_message.caption or "")
                                
                                logger.info(f"Successfully published {message_type} to channel {target_channel} without caption")
                                
                                if is_paraphrased:
                                    status_text = "Перефразированный "
                                elif is_edited:
                                    status_text = "Отредактированный "
                                else:
                                    status_text = ""
                                # Обновляем сообщения у всех админов
                                for admin_id, messages in post_info['admin_messages'].items():
                                    try:
                                        if messages['notification']:
                                            await messages['notification'].edit_text(
                                                f"✅ {status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel} (без подписи)"
                                            )
                                    except Exception as e:
                                        logger.error(f"Error updating admin {admin_id} message: {str(e)}")
                                
                                await callback_query.answer(
                                    f"{status_text}{message_type.capitalize()} успешно опубликован в канал {target_channel} (без подписи)", 
                                    show_alert=True
                                )
                                
                                # Удаляем информацию о посте после успешной публикации
                                del pending_posts[message_id]
                            except Exception as retry_error:
                                raise Exception(f"Не удалось опубликовать {message_type} в канал {target_channel}: {retry_error}")
                        else:
                            raise copy_error
                    
            except Exception as e:
                error_msg = str(e)
                logger.error(f"Error in approve action: {error_msg}", exc_info=True)
                await callback_query.answer("Произошла ошибка при публикации", show_alert=True)
                await bot.send_message(
                    callback_query.from_user.id,
                    f"Ошибка при публикации: {error_msg}"
                )
                return

        elif action == "reject":
            original_message = post_info['original_message']
            message_type = "пост"
            
            if original_message.voice:
                message_type = "голосовое сообщение"
            elif original_message.video_note:
                message_type = "видеосообщение"
            
            # Проверяем, является ли это перефразированным или отредактированным сообщением
            is_paraphrased = post_info.get('is_paraphrased', False)
            is_edited = post_info.get('is_edited', False)
            if is_paraphrased:
                status_text = "перефразированный "
            elif is_edited:
                status_text = "отредактированный "
            else:
                status_text = ""
                
            # Обновляем сообщения у всех админов
            for admin_id, messages in post_info['admin_messages'].items():
                try:
                    if messages['notification']:
                        await messages['notification'].edit_text(f"❌ {status_text}{message_type.capitalize()} был отклонен")
                except Exception as e:
                    logger.error(f"Error updating admin {admin_id} message: {str(e)}")
            
            await callback_query.answer(f"{status_text}{message_type.capitalize()} отклонен", show_alert=True)
            
            # Удаляем информацию о посте
            del pending_posts[message_id]
        
    except Exception as e:
        logger.error(f"Error in handle_callback: {str(e)}", exc_info=True)
        try:
            await bot.send_message(
                callback_query.from_user.id,
                f"Произошла ошибка: {str(e)}"
            )
        except Exception as send_error:
            logger.warning(f"Failed to send error message: {send_error}")

def main():
    try:
        logger.info("=== Starting Notification Bot ===")
        logger.info("Press Ctrl+C to stop the bot")
        bot.run()
    except Exception as e:
        logger.error(f"Error starting bot: {str(e)}", exc_info=True)

if __name__ == '__main__':
    main()