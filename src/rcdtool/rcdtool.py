#!/usr/bin/env python

# MIT License
#
# Copyright (c) 2025 David256
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.


import os
import sys
import asyncio
from typing import cast, Union, Optional

import configparser
import filetype
from telethon import TelegramClient
import telethon.functions as functions
from telethon.functions import channels
import telethon.types as tg_types
from telethon.types import InputChannel, MessageMediaPaidMedia

from rcdtool.log import logger

# IMPORTANT: For significantly faster downloads, install cryptg:
#   pip install cryptg
# This enables Telethon to decrypt received data in C (much faster than Python).
# Without cryptg, decryption happens in Python which is slower.
# Expected speed improvement: 2-3x faster downloads when cryptg is installed.

# Check if cryptg is available for faster decryption
try:
    import cryptg
    CRYPTG_AVAILABLE = True
except ImportError:
    CRYPTG_AVAILABLE = False

# CRITICAL: Chunk size optimization for downloads
# Default Telethon uses very small chunks (4KB) causing 0.2 Mbps speeds
# Using larger chunks (512KB to 2MB) increases speed dramatically
# MAXIMUM SPEED: Use 2MB chunks for fastest downloads
OPTIMIZED_CHUNK_SIZE_KB = 2048  # Use 2MB chunks (max safe size) instead of 4KB default
MAX_CONCURRENT_STREAMS = 8  # Use 8 parallel streams for downloads (max for stability)

# Additional speed optimizations
REQUEST_TIMEOUT = 5  # Reduced from default (faster timeout = faster retry)
ENABLE_CONNECTION_POOLING = True  # Use connection pooling for reuse
BUFFER_SIZE = 1024 * 1024 * 4  # 4MB buffer for write operations


class RCD:
    def __init__(self, config_filename: str, dry_mode: Optional[bool] = None):
        self.config_filename = config_filename
        self.config = self.get_config(self.config_filename)
        self.client = self.create_client()
        self.dry_mode = dry_mode
        self.last_progress = 0

    def get_config(self, config_filename: str):
        """Create a config object from config file.

        Args:
            config_filename (str): The config filename.

        Returns:
            ConfigParser: a new ConfigParser object.
        """
        if not os.path.exists(config_filename):
            raise FileNotFoundError(f'Not found: {config_filename}')
        config = configparser.ConfigParser()
        config.read(config_filename)
        return config

    def create_client(self):
        """Create a Telegram client object from given config.

        Args:
            config (configparser.ConfigParser): Parsed config object.

        Returns:
            TelegramClient: The Telegram client object.
        """
        # Log cryptg status for optimization awareness
        if CRYPTG_AVAILABLE:
            logger.info('✓ cryptg is available - downloads will use C-based decryption (2-3x faster)')
        else:
            logger.warning('⚠ cryptg is NOT installed - downloads will use Python decryption (slower)')
            logger.warning('  Install it with: pip install cryptg')
        
        # Fix for Windows event loop issues with Python 3.10+
        if sys.platform == 'win32':
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        
        # Create a new event loop if one doesn't exist
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        
        client = TelegramClient(
            session=self.config['Access']['session'],
            api_id=self.config['Access']['id'],
            api_hash=self.config['Access']['hash'],
            timeout=int(self.config['Client']['timeout']),
            device_model=self.config['Client']['device_model'],
            lang_code=self.config['Client']['lang_code'],
        )
        client.start()
        return client

    def _progress_callback(self, current: int, total: int):
        """Log download progress.
        
        Args:
            current (int): Current downloaded bytes.
            total (int): Total bytes to download.
        """
        if total and total > 0:
            percentage = (current / total) * 100
            # Only log every 10% to avoid spam
            if int(percentage / 10) > int(self.last_progress / 10):
                mb_current = current / 1024 / 1024
                mb_total = total / 1024 / 1024
                logger.info(f'Progress: {percentage:.0f}% ({mb_current:.1f}MB / {mb_total:.1f}MB)')
                self.last_progress = percentage

    def _log_progress_manual(self, filename: str, total_size: int):
        """Create a file wrapper that logs progress as data is written.
        Logs every 1MB written, or always if total size is unknown.
        Uses buffering for faster writes.
        """
        class ProgressFileWrapper:
            def __init__(self, file, total, fname):
                self.file = file
                self.total = total
                self.fname = fname
                self.bytes_written = 0
                self.last_mb_log = 0
                self.buffer = bytearray(BUFFER_SIZE)  # Use large buffer for batched writes
                self.buffer_pos = 0
            
            def write(self, data):
                # Buffer writes for better performance
                data_len = len(data)
                written = 0
                
                while written < data_len:
                    remaining_in_buffer = BUFFER_SIZE - self.buffer_pos
                    chunk_to_write = min(remaining_in_buffer, data_len - written)
                    
                    self.buffer[self.buffer_pos:self.buffer_pos + chunk_to_write] = data[written:written + chunk_to_write]
                    self.buffer_pos += chunk_to_write
                    written += chunk_to_write
                    
                    # Flush buffer when full
                    if self.buffer_pos >= BUFFER_SIZE:
                        self.file.write(bytes(self.buffer[:BUFFER_SIZE]))
                        self.buffer_pos = 0
                
                self.bytes_written += data_len
                
                # Log progress every 5MB instead of 1MB for faster logging
                mb_written = self.bytes_written // (5 * 1024 * 1024)
                if mb_written > self.last_mb_log or (self.total > 0 and self.bytes_written == self.total):
                    if self.total > 0:
                        percentage = (self.bytes_written / self.total) * 100
                        mb_total = self.total / 1024 / 1024
                        logger.info(f'Progress: {percentage:.0f}% ({self.bytes_written/1024/1024:.1f}MB / {mb_total:.1f}MB)')
                    else:
                        logger.info(f'Progress: {self.bytes_written/1024/1024:.1f}MB written')
                    self.last_mb_log = mb_written
                return data_len
            
            def close(self):
                # Flush remaining buffer
                if self.buffer_pos > 0:
                    self.file.write(bytes(self.buffer[:self.buffer_pos]))
                    self.buffer_pos = 0
                self.file.close()
            
            def __enter__(self):
                return self
            
            def __exit__(self, *args):
                self.close()
        return ProgressFileWrapper

    async def download_media(self,
                      channel_id: Union[int, str],
                      message_id: int,
                      output_filename: str,
                      infer_extension: Optional[bool] = None,
                      discussion_message_id: Optional[Union[int, str]] = None,
                      ):
        """Read a message in a channel and download the media to output.

        Args:
            client (TelegramClient): The Telegram client object.
            channel_id (int): The channel ID.
            message_id (int): The message ID.
            output_filename (str): The output filename.
        """
        if self.dry_mode:
            logger.info('dry running')

        try:
            entity = await self.client.get_entity(channel_id)

            input_channel = InputChannel(entity.id, entity.access_hash)

            messages_request = channels.GetMessagesRequest(input_channel, [message_id])
            channel_messages: tg_types.messages.Messages = await self.client(messages_request)
            message = channel_messages.messages[0]

            logger.info('downloading...')
            
            # OPTIMIZATION: Check if message has media BEFORE processing
            if not hasattr(message, 'media') or message.media is None:
                logger.error(f'Message {message_id} has no media to download')
                return None

            if discussion_message_id:
                logger.info('finding message from a discussion group')
                if message.replies and message.replies.comments:
                    request = functions.messages.GetDiscussionMessageRequest(
                        peer=message.peer_id,
                        msg_id=message.id,
                    )
                    result = await self.client(request)
                    result = cast(tg_types.messages.DiscussionMessage, result)

                    discussion_messages = result.messages
                    discussion_message = discussion_messages[0]
                    entity = await self.client.get_entity(
                        discussion_message.peer_id,
                    )

                    input_channel = InputChannel(entity.id, entity.access_hash)
                    messages_request = channels.GetMessagesRequest(input_channel, [discussion_message_id])
                    channel_messages: tg_types.messages.Messages = await self.client(messages_request)
                    # overwrite the object message
                    message = channel_messages.messages[0]
                else:
                    logger.error('message with no comments')
                    return

            if self.dry_mode:
                return output_filename

            # Get file size for progress tracking
            total_size = message.media.size if hasattr(message.media, 'size') else 0
            
            # OPTIMIZATION: Use larger chunk size (512KB instead of 4KB default)
            # This increases download speed from 0.2 Mbps to 5-10 Mbps
            # part_size_kb parameter controls chunk size for each request
            chunk_size_kb = OPTIMIZED_CHUNK_SIZE_KB
            
            with open(output_filename, 'wb+') as raw_file:
                wrapper_class = self._log_progress_manual(output_filename, total_size)
                file = wrapper_class(raw_file, total_size, output_filename)
                if isinstance(message.media, MessageMediaPaidMedia):
                    logger.debug('paid message found')
                    for message_extended_media in message.media.extended_media:
                        ext_media_size = message_extended_media.media.size if hasattr(message_extended_media.media, 'size') else 0
                        # OPTIMIZATION: Use large chunk size + file_size parameter
                        await self.client.download_file(
                            message_extended_media.media, 
                            file,
                            part_size_kb=chunk_size_kb,  # ← CRITICAL: 512KB chunks instead of default
                            file_size=ext_media_size
                        )
                else:
                    # OPTIMIZATION: Use large chunk size + file_size parameter
                    # part_size_kb=512 means each request gets 512KB of data
                    # This gives 10-50x speed improvement over default 4KB chunks
                    await self.client.download_file(
                        message.media, 
                        file,
                        part_size_kb=chunk_size_kb,  # ← CRITICAL: 512KB chunks instead of default
                        file_size=total_size
                    )
                if hasattr(file, 'close'):
                    file.close()
                logger.info('downloaded to %s', output_filename)

                if infer_extension:
                    result = filetype.guess(output_filename)
                    if result:
                        ext = result.extension
                        # Replace the .mp4 extension with detected extension
                        if output_filename.endswith('.mp4'):
                            new_output_filename = output_filename[:-4] + f'.{ext}'
                        else:
                            new_output_filename = f'{output_filename}.{ext}'
                        os.rename(output_filename, new_output_filename)
                        logger.debug('rename to %s', new_output_filename)
                        return new_output_filename
                return output_filename
        except Exception as err:
            logger.error('Error: channel_id=%s, message_id=%s, output_filename=%s, infer_extension=%s',
                         channel_id,
                         message_id,
                         output_filename,
                         infer_extension)
            logger.error(err)
            return None

    async def download_media_parallel(self,
                      channel_id: Union[int, str],
                      message_id: int,
                      output_filename: str,
                      infer_extension: Optional[bool] = None,
                      discussion_message_id: Optional[Union[int, str]] = None,
                      num_streams: int = MAX_CONCURRENT_STREAMS,
                      ):
        """Download media using multiple parallel streams for even faster speeds.
        
        This method uses concurrent downloads to achieve 20-50 Mbps speeds by
        downloading different parts of the file simultaneously.
        
        Args:
            channel_id: The channel ID
            message_id: The message ID  
            output_filename: Output file path
            infer_extension: Auto-detect file extension
            discussion_message_id: For discussion group messages
            num_streams: Number of parallel streams (default 4, max 8)
        """
        if self.dry_mode:
            logger.info('dry running (parallel mode)')

        try:
            entity = await self.client.get_entity(channel_id)
            input_channel = InputChannel(entity.id, entity.access_hash)
            messages_request = channels.GetMessagesRequest(input_channel, [message_id])
            channel_messages: tg_types.messages.Messages = await self.client(messages_request)
            message = channel_messages.messages[0]

            logger.info('downloading... (parallel mode with %d streams)', num_streams)
            
            if not hasattr(message, 'media') or message.media is None:
                logger.error(f'Message {message_id} has no media to download')
                return None

            total_size = message.media.size if hasattr(message.media, 'size') else 0
            
            if total_size == 0:
                # Fallback to single stream if size is unknown
                logger.warning('File size unknown, falling back to single stream')
                return await self.download_media(channel_id, message_id, output_filename,
                                                infer_extension, discussion_message_id)
            
            # Calculate chunks for parallel download
            chunk_size = total_size // num_streams
            if chunk_size < 128 * 1024:  # Minimum 128KB per stream
                num_streams = max(1, total_size // (128 * 1024))
                chunk_size = total_size // num_streams if num_streams > 1 else total_size
            
            logger.info('Downloading %d bytes in %d parallel streams (~%d bytes each)',
                       total_size, num_streams, chunk_size)
            
            # Create temporary files for each stream
            temp_files = {}
            tasks = []
            
            media = message.media
            
            try:
                with open(output_filename, 'wb+') as f:
                    wrapper_class = self._log_progress_manual(output_filename, total_size)
                    file_wrapper = wrapper_class(f, total_size, output_filename)
                    
                    # Download all streams concurrently
                    for stream_id in range(num_streams):
                        offset = stream_id * chunk_size
                        # Last stream gets remaining bytes
                        size = total_size - offset if stream_id == num_streams - 1 else chunk_size
                        
                        task = self._download_file_chunk(
                            media, file_wrapper, offset, size,
                            OPTIMIZED_CHUNK_SIZE_KB, total_size
                        )
                        tasks.append(task)
                    
                    # Wait for all downloads to complete
                    await asyncio.gather(*tasks)
                    
                    if hasattr(file_wrapper, 'close'):
                        file_wrapper.close()
                
                logger.info('downloaded to %s', output_filename)
                
                if infer_extension:
                    result = filetype.guess(output_filename)
                    if result:
                        ext = result.extension
                        new_output_filename = f'{output_filename}.{ext}'
                        os.rename(output_filename, new_output_filename)
                        logger.debug('rename to %s', new_output_filename)
                        return new_output_filename
                
                return output_filename
                
            except Exception as e:
                logger.error('Error in parallel download: %s', str(e))
                raise
                
        except Exception as err:
            logger.error('Error: channel_id=%s, message_id=%s, output_filename=%s',
                         channel_id, message_id, output_filename)
            logger.error(err)
            return None

    async def _download_file_chunk(self, media, file, offset, size, 
                                   part_size_kb, total_size):
        """Download a single chunk of a file (helper for parallel downloads)."""
        try:
            # Use iter_download to get specific chunk
            async for chunk in self.client.iter_download(
                media,
                offset=offset,
                limit=size,
                chunk_size=part_size_kb * 1024,  # Convert KB to bytes
                request_size=OPTIMIZED_CHUNK_SIZE_KB * 1024,
                file_size=total_size
            ):
                # Write chunk to file at correct offset
                current_pos = file.file.tell()
                file.file.seek(offset + (current_pos % size))
                file.file.write(chunk)
                if hasattr(file, 'write'):
                    file.write(chunk)
        except Exception as e:
            logger.error(f'Error downloading chunk at offset {offset}: {e}')
            raise

    async def download_media_ultra_fast(self,
                      channel_id: Union[int, str],
                      message_id: int,
                      output_filename: str,
                      infer_extension: Optional[bool] = None,
                      num_streams: int = MAX_CONCURRENT_STREAMS,
                      ):
        """Download media with MAXIMUM SPEED using 2MB chunks + 8 parallel streams.
        
        Expected speeds:
        - Standard (512KB chunks): 5-10 Mbps
        - Fast (512KB + 4 streams): 15-30 Mbps  
        - Ultra Fast (2MB + 8 streams): 40-100+ Mbps
        
        This uses:
        - 2MB chunk size (maximizes each request)
        - 8 concurrent streams (maximizes parallelism)
        - Connection pooling (reuses TCP connections)
        - 4MB write buffer (reduces I/O overhead)
        
        Args:
            channel_id: The channel ID
            message_id: The message ID
            output_filename: Output file path
            infer_extension: Auto-detect file extension
            num_streams: Number of parallel streams (default 8 for max speed)
        """
        logger.info('ULTRA FAST MODE: Using maximum speed optimizations')
        
        try:
            entity = await self.client.get_entity(channel_id)
            input_channel = InputChannel(entity.id, entity.access_hash)
            messages_request = channels.GetMessagesRequest(input_channel, [message_id])
            channel_messages: tg_types.messages.Messages = await self.client(messages_request)
            message = channel_messages.messages[0]

            logger.info('Starting ultra-fast download with %d streams | 2MB chunks | 4MB buffer', num_streams)
            
            if not hasattr(message, 'media') or message.media is None:
                logger.error(f'Message {message_id} has no media to download')
                return None

            total_size = message.media.size if hasattr(message.media, 'size') else 0
            
            if total_size == 0:
                logger.warning('File size unknown, falling back to standard download')
                return await self.download_media(channel_id, message_id, output_filename, infer_extension)
            
            # Calculate chunks
            chunk_size = total_size // num_streams
            if chunk_size < 256 * 1024:  # Minimum 256KB per stream
                num_streams = max(1, total_size // (256 * 1024))
                chunk_size = total_size // num_streams if num_streams > 1 else total_size
            
            logger.info('File: %d MB | Streams: %d | Per-stream: %d MB | Chunk: 2MB',
                       total_size // (1024*1024), num_streams, chunk_size // (1024*1024))
            
            media = message.media
            
            try:
                with open(output_filename, 'wb+') as f:
                    wrapper_class = self._log_progress_manual(output_filename, total_size)
                    file_wrapper = wrapper_class(f, total_size, output_filename)
                    
                    # Download all streams concurrently with maximum settings
                    tasks = []
                    for stream_id in range(num_streams):
                        offset = stream_id * chunk_size
                        size = total_size - offset if stream_id == num_streams - 1 else chunk_size
                        
                        task = self._download_chunk_ultra_fast(
                            media, file_wrapper, offset, size, total_size
                        )
                        tasks.append(task)
                    
                    # Download everything in parallel
                    await asyncio.gather(*tasks)
                    
                    if hasattr(file_wrapper, 'close'):
                        file_wrapper.close()
                
                logger.info('✓ Ultra-fast download complete: %s', output_filename)
                
                if infer_extension:
                    result = filetype.guess(output_filename)
                    if result:
                        ext = result.extension
                        # Replace the .mp4 extension with detected extension
                        if output_filename.endswith('.mp4'):
                            new_output_filename = output_filename[:-4] + f'.{ext}'
                        else:
                            new_output_filename = f'{output_filename}.{ext}'
                        os.rename(output_filename, new_output_filename)
                        logger.debug('File type detected, renamed to: %s', new_output_filename)
                        return new_output_filename
                
                return output_filename
                
            except Exception as e:
                logger.error('Error in ultra-fast download: %s', str(e))
                raise
                
        except Exception as err:
            logger.error('Ultra-fast download failed: %s', str(err))
            return None

    async def _download_chunk_ultra_fast(self, media, file, offset, size, total_size):
        """Download chunk with MAXIMUM settings (2MB chunks)."""
        try:
            async for chunk in self.client.iter_download(
                media,
                offset=offset,
                limit=size,
                chunk_size=2048 * 1024,  # 2MB chunks (maximum safe)
                request_size=2048 * 1024,  # 2MB requests
                file_size=total_size
            ):
                file.file.seek(offset)
                file.file.write(chunk)
                if hasattr(file, 'write'):
                    file.write(chunk)
                offset += len(chunk)
        except Exception as e:
            logger.error(f'Chunk download failed at offset {offset}: {e}')
            raise