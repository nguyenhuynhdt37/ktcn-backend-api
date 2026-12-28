import hashlib
import html
import io
import re
import threading
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import boto3
from anyio.to_thread import run_sync
from botocore.config import Config
from loguru import logger
from PIL import Image
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    BadRequestException,
    ForbiddenException,
    NotFoundException,
)
from app.modules.media.models import MediaItem

# Content types a browser executes as a document/script. Served from the API
# origin they would run with the admin's session, so they are never accepted.
ACTIVE_CONTENT_TYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "text/xml",
    "application/xml",
    "text/javascript",
    "application/javascript",
    "application/x-javascript",
    "application/ecmascript",
    "text/ecmascript",
    "text/css",
    "text/xsl",
    "application/xslt+xml",
    "application/x-shockwave-flash",
    "application/x-httpd-php",
    "message/rfc822",
    "multipart/x-mixed-replace",
})

# Types that are safe to render inline when requested through the API origin.
INLINE_SAFE_CONTENT_TYPES = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
    "image/bmp", "image/x-icon", "image/vnd.microsoft.icon", "image/svg+xml",
    "application/pdf",
    "video/mp4", "video/webm", "video/ogg",
    "audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/webm",
})

# Passive media types allowed for Collaborator article/profile uploads.
COLLABORATOR_ALLOWED_MEDIA_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
    "image/avif",
    "application/pdf",
    "video/mp4",
    "video/webm",
    "video/ogg",
    "audio/mpeg",
    "audio/mp4",
    "audio/ogg",
    "audio/wav",
    "audio/webm",
})

# Chỉ mở các định dạng ảnh web. Để Pillow tự đoán thì tệp EPS khai là ảnh sẽ được
# chuyển cho Ghostscript, tức là chạy mã PostScript do người tải lên viết.
IMAGE_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "AVIF", "BMP", "ICO", "TIFF")

SVG_DANGEROUS_PATTERN = re.compile(
    r"<\s*(script|foreignobject|iframe|embed|object|handler|listener)\b"
    r"|\bon[a-z]+\s*="  # any event handler (onload, onbegin, ...)
    r"|(javascript|vbscript)\s*:"  # script URLs
    r"|data\s*:\s*(text/html|image/svg\+xml)"  # embedded HTML/SVG documents
    r"|<!entity"  # XML entity tricks
    r"|<\?\s*xml-stylesheet",  # external XSL stylesheets
)


def sanitize_media_filename(filename: str | None, max_length: int = 255) -> str:
    """Chuẩn hóa tên file upload: loại bỏ path, ký tự điều khiển và giới hạn độ dài."""
    raw = (filename or "").replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "", raw).strip()
    if not cleaned or cleaned in (".", ".."):
        return "unnamed"
    if len(cleaned) <= max_length:
        return cleaned
    if "." in cleaned:
        stem, dot, ext = cleaned.rpartition(".")
        if stem and len(ext) <= 20:
            keep = max_length - len(ext) - 1
            return f"{stem[:keep]}.{ext}" if keep > 0 else cleaned[:max_length]
    return cleaned[:max_length]


def normalize_content_type(content_type: str | None) -> str:
    return (content_type or "").split(";")[0].strip().lower()


def is_active_content_type(content_type: str | None) -> bool:
    normalized = normalize_content_type(content_type)
    if normalized == "image/svg+xml":
        return False  # allowed, but scanned on upload and sandboxed when served
    if normalized and not re.fullmatch(r"[\w.+-]+/[\w.+-]+", normalized):
        return True  # loại tệp sai cú pháp (có xuống dòng...) không được đưa vào header
    return normalized in ACTIVE_CONTENT_TYPES or normalized.endswith(("+xml", "html"))


def build_content_disposition(
    filename: str | None, disposition: str = "attachment"
) -> str:
    """RFC 6266 header value that survives non-ASCII (Vietnamese) file names."""
    name = (filename or "download").replace("\r", " ").replace("\n", " ")
    ascii_fallback = (
        name.encode("ascii", "ignore")
        .decode("ascii")
        .replace("\\", "_")
        .replace('"', "_")
        .strip()
        or "download"
    )
    encoded_name = quote(name, safe="")
    return (
        f'{disposition}; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{encoded_name}"
    )


def build_public_media_headers(content_type: str | None) -> tuple[str, dict[str, str]]:
    """
    Decide how a stored object may be returned from the API origin.
    Anything that is not a known passive type is forced to download as an
    opaque binary, and SVG is sandboxed so embedded script can never run with
    the origin's cookies.
    """
    normalized = normalize_content_type(content_type) or "application/octet-stream"
    headers = {"X-Content-Type-Options": "nosniff"}
    if normalized not in INLINE_SAFE_CONTENT_TYPES:
        headers["Content-Disposition"] = "attachment"
        headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return "application/octet-stream", headers
    if normalized == "image/svg+xml":
        headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        )
    return normalized, headers


def validate_magic_bytes(content: bytes, content_type: str) -> bool:
    """
    Validates that the file contents match the expected MIME signature (Magic Bytes).
    """
    if not content:
        return False

    # Standard signatures (Magic Bytes)
    if content_type.startswith("image/png"):
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    elif content_type.startswith("image/jpeg") or content_type.startswith("image/jpg"):
        return content.startswith(b"\xff\xd8\xff")
    elif content_type.startswith("image/gif"):
        return content.startswith(b"GIF87a") or content.startswith(b"GIF89a")
    elif content_type.startswith("image/webp"):
        return content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    elif content_type == "application/pdf":
        return content.startswith(b"%PDF")
    elif content_type == "image/svg+xml" or content_type.endswith("svg+xml"):
        try:
            text = content[:1000].decode("utf-8", errors="ignore").lower()
            return "<svg" in text
        except Exception:
            return False

    # Allow other files without validation (like docx, xlsx, etc. or dynamic validation)
    return True


def check_svg_safety(content: bytes) -> bool:
    """
    Scans SVG content for potential XSS payloads like script tags or onload attributes.
    """
    try:
        if content[:2] in (b"\xff\xfe", b"\xfe\xff") or content[:4] in (
            b"\x00\x00\xfe\xff",
            b"\xff\xfe\x00\x00",
        ):
            return False  # UTF-16/UTF-32 would hide markup from the scan below
        text = content.decode("utf-8", errors="ignore").lower()
        if SVG_DANGEROUS_PATTERN.search(text) is not None:
            return False
        unescaped = html.unescape(text).lower()
        if SVG_DANGEROUS_PATTERN.search(unescaped) is not None:
            return False
        compact = re.sub(r"[\x00-\x20\x7f]+", "", unescaped)
        danger_scheme = r"(javascript|vbscript|data:(text/html|image/svg\+xml)):"
        if re.search(danger_scheme, compact):
            return False
        return True
    except Exception:
        return False


def sanitize_image_metadata(file_content: bytes) -> tuple[bytes, int, int]:
    """
    Loads image with Pillow, strips EXIF metadata, and returns clean bytes,
    width, and height. Runs inside a threadpool.
    """
    img = Image.open(io.BytesIO(file_content), formats=IMAGE_FORMATS)
    if img.width * img.height > 50_000_000:
        raise ValueError("Image pixel dimensions exceed safety limit")
    # exif_transpose trả về ảnh mới không còn thông tin định dạng, nên phải giữ lại từ đây.
    img_format = "JPEG" if img.format == "MPO" else img.format or "PNG"
    frames = getattr(img, "n_frames", 1) if img_format in {"GIF", "WEBP", "PNG", "AVIF"} else 1
    if frames > 1:
        if img.width * img.height * frames > 200_000_000:
            raise ValueError("Animated image exceeds safety limit")
        out_io = io.BytesIO()
        img.save(out_io, format=img_format, save_all=True, exif=b"")
        return out_io.getvalue(), img.width, img.height

    # Auto rotate based on EXIF orientation if available
    try:
        from PIL import ImageOps
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass

    width, height = img.width, img.height

    # Re-save to strip metadata (EXIF is not passed)
    out_io = io.BytesIO()
    options = {"quality": 90} if img_format in {"JPEG", "WEBP", "AVIF"} else {}
    img.save(out_io, format=img_format, **options)
    return out_io.getvalue(), width, height


class MediaService:
    """
    Independent Media Management Service.
    Encapsulates all logic for MinIO storage interaction and database file metadata.
    """

    _init_lock = threading.Lock()

    def __init__(self) -> None:
        self._s3_client: Any = None
        self._bucket_checked: bool = False

    @property
    def s3_client(self) -> Any:
        client = getattr(self, "_s3_client", None)
        if client is None:
            with self._init_lock:
                client = getattr(self, "_s3_client", None)
                if client is None:
                    scheme = "https" if settings.MINIO_SECURE else "http"
                    endpoint = f"{scheme}://{settings.MINIO_INTERNAL_ENDPOINT}"
                    client = boto3.client(
                        "s3",
                        endpoint_url=endpoint,
                        aws_access_key_id=settings.MINIO_ACCESS_KEY,
                        aws_secret_access_key=settings.MINIO_SECRET_KEY,
                        config=Config(signature_version="s3v4"),
                    )
                    self._s3_client = client
                    if not getattr(self, "_bucket_checked", False):
                        self._bucket_checked = True
                        self._ensure_bucket_exists()
        return client

    @s3_client.setter
    def s3_client(self, value: Any) -> None:
        self._s3_client = value
        self._bucket_checked = True

    def _ensure_bucket_exists(self) -> None:
        """
        Validates default bucket existence and attempts auto-creation if missing.
        Configures public read policy for media retrieval.
        """
        import json
        bucket_name = settings.MINIO_BUCKET
        try:
            self.s3_client.head_bucket(Bucket=bucket_name)
        except Exception:
            try:
                self.s3_client.create_bucket(Bucket=bucket_name)
                logger.info(f"Đã tự động tạo MinIO bucket: '{bucket_name}'")
            except Exception as e:
                logger.warning(
                    f"Không thể kiểm tra hoặc tạo bucket '{bucket_name}': {e}. "
                    "Hãy chắc chắn MinIO service đang chạy."
                )
                return

        # Set public read policy so browser can access uploaded files
        try:
            policy = {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": "*",
                        "Action": ["s3:GetObject"],
                        "Resource": [f"arn:aws:s3:::{bucket_name}/*"]
                    }
                ]
            }
            self.s3_client.put_bucket_policy(
                Bucket=bucket_name, Policy=json.dumps(policy)
            )
        except Exception as e:
            logger.warning(f"Không thể cập nhật policy cho bucket '{bucket_name}': {e}")

    # ─── Folder Management ────────────────────────────────────────────────────

    async def create_folder(
        self, db: AsyncSession, name: str, parent_id: uuid.UUID | None = None
    ) -> MediaItem:
        """
        Creates a logical directory in the database.
        """
        if parent_id:
            await self._verify_parent_exists_and_is_folder(db, parent_id)

        folder = MediaItem(
            name=name,
            is_folder=True,
            parent_id=parent_id,
        )
        db.add(folder)
        await db.commit()
        await db.refresh(folder)
        return folder

    async def list_directory(
        self, db: AsyncSession, parent_id: uuid.UUID | None = None
    ) -> list[MediaItem]:
        """
        Lists files and subdirectories located inside a specific parent folder.
        """
        if parent_id:
            await self._verify_parent_exists_and_is_folder(db, parent_id)

        stmt = (
            select(MediaItem)
            .where(MediaItem.parent_id == parent_id)
            .order_by(MediaItem.is_folder.desc(), MediaItem.name.asc())
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    # ─── File Management ──────────────────────────────────────────────────────

    async def upload_file(  # noqa: C901
        self,
        db: AsyncSession,
        file_content: bytes,
        filename: str,
        content_type: str,
        parent_id: uuid.UUID | None = None,
    ) -> MediaItem:
        """
        Uploads file to MinIO, calculates metadata/dimensions, generates thumbnail,
        and saves registry to Database.
        """
        if parent_id:
            await self._verify_parent_exists_and_is_folder(db, parent_id)

        safe_filename = sanitize_media_filename(filename)

        # 0. Security Validations
        content_type = (
            normalize_content_type(content_type) or "application/octet-stream"
        )
        if is_active_content_type(content_type):
            raise BadRequestException(
                message="Định dạng tập tin này không được phép tải lên.",
                error_code="UNSUPPORTED_FILE_TYPE",
            )

        # Validate Magic Bytes (File Signatures)
        if not validate_magic_bytes(file_content, content_type):
            raise BadRequestException(
                message="Nội dung tập tin không khớp với định dạng được khai báo.",
                error_code="INVALID_FILE_SIGNATURE",
            )

        # SVG Protection against script/XSS injection
        if content_type == "image/svg+xml" or content_type.endswith("svg+xml"):
            if not check_svg_safety(file_content):
                raise BadRequestException(
                    message="Tập tin SVG không an toàn, chứa mã độc hại.",
                    error_code="UNSAFE_SVG_FILE",
                )

        # 1. Image Sanitization (Strip EXIF & Re-encode)
        width, height = None, None
        thumbnail_key = None

        if content_type.startswith("image/") and not content_type.endswith("svg+xml"):
            try:
                # Sanitize original image (Remove EXIF)
                file_content, width, height = await run_sync(
                    sanitize_image_metadata, file_content
                )
            except Exception as e:
                logger.error(f"Lỗi khi xóa siêu dữ liệu ảnh: {e}")
                raise BadRequestException(
                    message="Tập tin hình ảnh không hợp lệ hoặc bị lỗi.",
                    error_code="INVALID_IMAGE_FILE",
                ) from e

        # Compute checksum and file details after sanitization
        size = len(file_content)
        checksum = hashlib.md5(file_content).hexdigest()

        # 2. Extract image thumbnail
        if content_type.startswith("image/") and not content_type.endswith("svg+xml"):
            try:
                # Run Image parsing on thread pool to keep event loop responsive
                _, _, thumbnail_bytes = await run_sync(
                    self._process_image_and_thumbnail, file_content
                )

                # If thumbnail was generated, upload to MinIO
                if thumbnail_bytes:
                    thumb_key = f"thumbs/{uuid.uuid4().hex}"
                    await run_sync(
                        lambda: self.s3_client.put_object(
                            Bucket=settings.MINIO_BUCKET,
                            Key=thumb_key,
                            Body=thumbnail_bytes,
                            ContentType=content_type,
                        )
                    )
                    thumbnail_key = thumb_key
            except Exception as e:
                logger.warning(f"Không thể tạo thumbnail cho '{filename}': {e}")

        # 3. Upload original file to MinIO S3
        object_key = f"files/{uuid.uuid4().hex}"
        await run_sync(
            lambda: self.s3_client.put_object(
                Bucket=settings.MINIO_BUCKET,
                Key=object_key,
                Body=file_content,
                ContentType=content_type,
            )
        )

        # 4. Save to Database (clean up S3 objects if commit fails)
        media_item = MediaItem(
            name=safe_filename,
            is_folder=False,
            parent_id=parent_id,
            object_key=object_key,
            thumbnail_key=thumbnail_key,
            bucket=settings.MINIO_BUCKET,
            mime_type=content_type,
            size=size,
            checksum=checksum,
            width=width,
            height=height,
        )
        db.add(media_item)
        try:
            await db.commit()
            await db.refresh(media_item)
            return media_item
        except Exception:
            await db.rollback()
            for orphan_key in (object_key, thumbnail_key):
                if orphan_key:
                    try:
                        await run_sync(
                            lambda k=orphan_key: self.s3_client.delete_object(
                                Bucket=settings.MINIO_BUCKET, Key=k
                            )
                        )
                    except Exception as cleanup_err:
                        logger.warning(
                            f"Failed to clean S3 object '{orphan_key}': {cleanup_err}"
                        )
            raise

    def _process_image_and_thumbnail(
        self, file_content: bytes
    ) -> tuple[int, int, bytes | None]:
        """
        Extracts width/height and generates a max 200px thumbnail.
        Runs inside threadpool.
        """
        img = Image.open(io.BytesIO(file_content), formats=IMAGE_FORMATS)
        width, height = img.width, img.height

        # Copy image and resize
        img_copy = img.copy()
        img_copy.thumbnail((200, 200))

        # Save thumbnail to buffer
        thumb_io = io.BytesIO()
        # Default to PNG if format is missing
        img_format = img.format or "PNG"
        img_copy.save(thumb_io, format=img_format)

        return width, height, thumb_io.getvalue()

    async def get_file_stream(
        self, db: AsyncSession, media_id: uuid.UUID
    ) -> tuple[bytes, str, str]:
        """
        Retrieves a file's binary content, name, and mime-type for download.
        """
        item = await self._get_item_or_raise(db, media_id)
        if item.is_folder:
            raise BadRequestException(
                message="Không thể tải xuống thư mục trực tiếp",
                error_code="DOWNLOAD_DIRECTORY_ERROR",
            )

        try:
            response = await run_sync(
                lambda: self.s3_client.get_object(
                    Bucket=item.bucket or settings.MINIO_BUCKET,
                    Key=item.object_key,
                )
            )
            # Read streaming body into memory
            body = await run_sync(lambda: response["Body"].read())
            return body, item.name, item.mime_type or "application/octet-stream"
        except Exception as e:
            logger.error(f"Lỗi tải xuống file vật lý từ MinIO: {e}")
            raise BadRequestException(
                message="Lỗi truy xuất file từ hệ thống lưu trữ",
                error_code="STORAGE_RETRIEVAL_ERROR",
            ) from e

    # ─── Operations (Delete, Move, Copy, Rename) ──────────────────────────────

    async def delete_item(self, db: AsyncSession, media_id: uuid.UUID) -> None:
        """
        Deletes a file or directory recursively.
        Physically removes S3 objects before database deletion.
        """
        item = await self._get_item_or_raise(db, media_id)

        # 1. Collect files to delete in MinIO
        files_to_delete: list[MediaItem] = []
        if item.is_folder:
            # Recursively collect all descendant files
            await self._collect_descendant_files(db, item.id, files_to_delete)
        else:
            files_to_delete.append(item)

        # 2. Delete S3 objects
        for file in files_to_delete:
            bucket = file.bucket or settings.MINIO_BUCKET
            if file.object_key:
                obj_key = file.object_key
                try:
                    await run_sync(
                        lambda b=bucket, k=obj_key: self.s3_client.delete_object(
                            Bucket=b,
                            Key=k,
                        )
                    )
                except Exception as e:
                    logger.warning(f"Lỗi xóa file '{obj_key}' từ MinIO: {e}")

            if file.thumbnail_key:
                thumb_key = file.thumbnail_key
                try:
                    await run_sync(
                        lambda b=bucket, k=thumb_key: self.s3_client.delete_object(
                            Bucket=b,
                            Key=k,
                        )
                    )
                except Exception as e:
                    logger.warning(
                        f"Lỗi xóa thumbnail '{thumb_key}' từ MinIO: {e}"
                    )

        # 3. Delete database record(s) - cascade handles child rows in DB
        await db.delete(item)
        await db.commit()

    async def rename_item(
        self, db: AsyncSession, media_id: uuid.UUID, new_name: str
    ) -> MediaItem:
        """
        Renames a logical file or directory (DB-only operation).
        """
        item = await self._get_item_or_raise(db, media_id)
        item.name = new_name
        item.updated_at = datetime.now(UTC)
        db.add(item)
        await db.commit()
        await db.refresh(item)
        return item

    async def move_item(
        self, db: AsyncSession, media_id: uuid.UUID, new_parent_id: uuid.UUID | None
    ) -> MediaItem:
        """
        Moves a file or directory to a different folder.
        Includes cyclic hierarchy detection.
        """
        item = await self._get_item_or_raise(db, media_id)

        if new_parent_id:
            # 1. Verify destination exists and is a folder
            await self._verify_parent_exists_and_is_folder(db, new_parent_id)

            # 2. Prevent circular move (into itself or its descendants)
            if item.is_folder:
                is_descendant = await self._is_folder_descendant_of(
                    db, new_parent_id, item.id
                )
                if media_id == new_parent_id or is_descendant:
                    raise BadRequestException(
                        message=(
                            "Không thể di chuyển thư mục vào chính nó "
                            "hoặc thư mục con của nó"
                        ),
                        error_code="CIRCULAR_MOVE_ERROR",
                    )

        item.parent_id = new_parent_id
        item.updated_at = datetime.now(UTC)
        db.add(item)
        await db.commit()
        await db.refresh(item)
        return item

    async def copy_file(
        self,
        db: AsyncSession,
        media_id: uuid.UUID,
        dest_parent_id: uuid.UUID | None = None,
    ) -> MediaItem:
        """
        Copies a file: Duplicates the MinIO object and inserts a new DB record.
        If copying a folder, recursively duplicates all files and nested structure.
        """
        item = await self._get_item_or_raise(db, media_id)

        if dest_parent_id:
            await self._verify_parent_exists_and_is_folder(db, dest_parent_id)

        if not item.is_folder:
            # 1. Copy S3 objects
            src_bucket = item.bucket or settings.MINIO_BUCKET
            new_object_key = f"files/{uuid.uuid4().hex}"
            try:
                await run_sync(
                    lambda: self.s3_client.copy_object(
                        Bucket=settings.MINIO_BUCKET,
                        Key=new_object_key,
                        CopySource={"Bucket": src_bucket, "Key": item.object_key},
                    )
                )
            except Exception as e:
                logger.error(f"Lỗi sao chép file vật lý trong MinIO: {e}")
                raise BadRequestException(
                    message="Không thể sao chép tệp tin trên hệ thống lưu trữ",
                    error_code="STORAGE_COPY_ERROR",
                ) from e

            new_thumbnail_key = None
            if item.thumbnail_key:
                new_thumbnail_key = f"thumbs/{uuid.uuid4().hex}"
                try:
                    await run_sync(
                        lambda: self.s3_client.copy_object(
                            Bucket=settings.MINIO_BUCKET,
                            Key=new_thumbnail_key,
                            CopySource={
                                "Bucket": src_bucket,
                                "Key": item.thumbnail_key,
                            },
                        )
                    )
                except Exception as e:
                    logger.warning(f"Lỗi sao chép ảnh thumbnail trong MinIO: {e}")

            # 2. Save DB copy
            copied_name = (
                sanitize_media_filename(f"Copy of {item.name}")
                if dest_parent_id == item.parent_id
                else sanitize_media_filename(item.name)
            )
            copied_item = MediaItem(
                name=copied_name,
                is_folder=False,
                parent_id=dest_parent_id,
                object_key=new_object_key,
                thumbnail_key=new_thumbnail_key,
                bucket=settings.MINIO_BUCKET,
                mime_type=item.mime_type,
                size=item.size,
                checksum=item.checksum,
                width=item.width,
                height=item.height,
            )
            db.add(copied_item)
            await db.commit()
            await db.refresh(copied_item)
            return copied_item

        else:
            # Recursively copy directory
            return await self._recursive_copy_folder(db, item, dest_parent_id)

    async def _recursive_copy_folder(
        self,
        db: AsyncSession,
        source_folder: MediaItem,
        dest_parent_id: uuid.UUID | None,
    ) -> MediaItem:
        """
        Recursively copies a folder structure.
        """
        # Create destination folder
        copied_folder_name = (
            sanitize_media_filename(f"Copy of {source_folder.name}")
            if dest_parent_id == source_folder.parent_id
            else sanitize_media_filename(source_folder.name)
        )
        new_folder = MediaItem(
            name=copied_folder_name,
            is_folder=True,
            parent_id=dest_parent_id,
        )
        db.add(new_folder)
        await db.flush()

        # Load child items of source_folder
        stmt = select(MediaItem).where(MediaItem.parent_id == source_folder.id)
        result = await db.execute(stmt)
        children = result.scalars().all()

        for child in children:
            if child.is_folder:
                await self._recursive_copy_folder(db, child, new_folder.id)
            else:
                # Copy file S3 objects
                child_bucket = child.bucket or settings.MINIO_BUCKET
                child_obj_key = child.object_key
                new_object_key = f"files/{uuid.uuid4().hex}"
                await run_sync(
                    lambda nk=new_object_key, cb=child_bucket, ck=child_obj_key: (
                        self.s3_client.copy_object(
                            Bucket=settings.MINIO_BUCKET,
                            Key=nk,
                            CopySource={"Bucket": cb, "Key": ck},
                        )
                    )
                )

                new_thumbnail_key = None
                if child.thumbnail_key:
                    child_thumb_key = child.thumbnail_key
                    new_thumbnail_key = f"thumbs/{uuid.uuid4().hex}"
                    await run_sync(
                        lambda nk=new_thumbnail_key,
                        cb=child_bucket,
                        ck=child_thumb_key: (
                            self.s3_client.copy_object(
                                Bucket=settings.MINIO_BUCKET,
                                Key=nk,
                                CopySource={"Bucket": cb, "Key": ck},
                            )
                        )
                    )

                copied_file = MediaItem(
                    name=child.name,
                    is_folder=False,
                    parent_id=new_folder.id,
                    object_key=new_object_key,
                    thumbnail_key=new_thumbnail_key,
                    bucket=settings.MINIO_BUCKET,
                    mime_type=child.mime_type,
                    size=child.size,
                    checksum=child.checksum,
                    width=child.width,
                    height=child.height,
                )
                db.add(copied_file)

        await db.commit()
        await db.refresh(new_folder)
        return new_folder

    # ─── S3 URL Operations ────────────────────────────────────────────────────

    async def get_url(self, db: AsyncSession, media_id: uuid.UUID) -> str:
        """
        Retrieves direct public link of S3 object.
        """
        item = await self._get_item_or_raise(db, media_id)
        if item.is_folder:
            raise BadRequestException(
                message="Thư mục không có đường dẫn URL file trực tiếp",
                error_code="DIRECTORY_URL_ERROR",
            )

        return f"/api/v1/portal/media/file/{item.object_key}"

    async def generate_presigned_upload_url(
        self, filename: str, content_type: str, expires_in: int = 3600
    ) -> dict[str, Any]:
        """
        Generates S3 Presigned POST URL for direct client S3 file uploads.
        """
        content_type = normalize_content_type(content_type)
        if (
            not content_type
            or is_active_content_type(content_type)
            or content_type == "image/svg+xml"
        ):
            # SVG cần được quét nội dung nên phải đi qua endpoint /upload
            raise BadRequestException(
                message="Định dạng tập tin này không được phép tải lên trực tiếp.",
                error_code="UNSUPPORTED_FILE_TYPE",
            )
        expires_in = max(60, min(int(expires_in), 3600))
        object_key = f"files/{uuid.uuid4().hex}"

        response = await run_sync(
            lambda: self.s3_client.generate_presigned_post(
                Bucket=settings.MINIO_BUCKET,
                Key=object_key,
                Fields={"Content-Type": content_type},
                Conditions=[
                    {"Content-Type": content_type},
                    ["starts-with", "$key", "files/"],
                    # Cùng giới hạn dung lượng với upload qua API
                    ["content-length-range", 1, settings.MAX_CONTENT_LENGTH],
                ],
                ExpiresIn=expires_in,
            )
        )
        return {
            "url": response["url"],
            "fields": response["fields"],
            "expires_in": expires_in,
        }

    async def generate_presigned_download_url(
        self, db: AsyncSession, media_id: uuid.UUID, expires_in: int = 3600
    ) -> str:
        """
        Generates a temporary secure presigned download link.
        """
        item = await self._get_item_or_raise(db, media_id)
        if item.is_folder:
            raise BadRequestException(
                message="Không thể tạo mã tải xuống cho thư mục",
                error_code="DIRECTORY_PRESIGNED_ERROR",
            )

        expires_in = max(60, min(int(expires_in), 3600))
        bucket = item.bucket or settings.MINIO_BUCKET
        url = await run_sync(
            lambda: self.s3_client.generate_presigned_url(
                ClientMethod="get_object",
                Params={"Bucket": bucket, "Key": item.object_key},
                ExpiresIn=expires_in,
            )
        )
        return url

    # ─── Access Control Helpers ───────────────────────────────────────────────

    def ensure_user_can_upload_media(
        self,
        *,
        current_user: Any,
        content_type: str | None,
        parent_id: uuid.UUID | None,
    ) -> None:
        """
        Giới hạn quyền upload media của tài khoản không phải Admin:
        - Không được upload trực tiếp vào cây thư mục thư viện chung (`parent_id` phải là None).
        - Cộng tác viên (`collaborator`) chỉ được tải các định dạng media thụ động phục vụ bài viết/ảnh đại diện.
        """
        if getattr(current_user, "is_admin", False):
            return

        if parent_id is not None:
            raise ForbiddenException(
                message="Bạn không có quyền tải tập tin vào thư mục thư viện hệ thống"
            )

        role = getattr(current_user, "role", "collaborator")
        if role not in ("faculty_admin", "collaborator"):
            raise ForbiddenException(
                message="Bạn không có quyền tải tập tin lên hệ thống"
            )

        if role == "faculty_admin" and not getattr(current_user, "allowed_department_ids", None):
            raise ForbiddenException(message="Tài khoản Khoa không có đơn vị đang hoạt động")

        normalized_type = normalize_content_type(content_type)
        if role == "collaborator" and normalized_type not in COLLABORATOR_ALLOWED_MEDIA_TYPES:
            raise ForbiddenException(
                message="Cộng tác viên chỉ được phép tải lên hình ảnh, âm thanh, video hoặc PDF phục vụ bài viết"
            )

    async def user_uploaded_media(
        self, db: AsyncSession, media_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        from app.modules.audit.models import AuditLog

        uploaded = select(AuditLog.id).where(
            AuditLog.actor_id == user_id,
            AuditLog.target_id == media_id,
            AuditLog.target_type == "media",
            AuditLog.action == "MEDIA_UPLOADED",
        )
        return bool(await db.scalar(select(uploaded.exists())))

    async def validate_avatar(
        self, db: AsyncSession, media_id: uuid.UUID, user_id: uuid.UUID, is_admin: bool
    ) -> None:
        item = await self._get_item_or_raise(db, media_id)
        if not is_admin and not await self.user_uploaded_media(db, media_id, user_id):
            raise ForbiddenException(message="Bạn chỉ được dùng ảnh đã tải lên làm ảnh đại diện")
        if item.is_folder or not item.object_key or not (item.mime_type or "").startswith("image/"):
            raise BadRequestException(message="Ảnh đại diện phải là tệp hình ảnh")

    async def ensure_user_can_access_media(
        self,
        db: AsyncSession,
        media_id: uuid.UUID,
        current_user: Any,
    ) -> MediaItem:
        """
        Kiểm tra quyền đọc/tải tài nguyên media qua admin router:
        - Admin / Super Admin: toàn quyền.
        - Cộng tác viên: chỉ ảnh đại diện cá nhân hoặc media do chính mình tải lên.
        - Tài khoản Khoa: chỉ ảnh đại diện cá nhân hoặc media gắn với bài viết / đơn vị / giảng viên / album / CTĐT thuộc allowed_department_ids.
        """
        item = await self._get_item_or_raise(db, media_id)
        if getattr(current_user, "is_admin", False):
            return item

        if item.is_folder or not item.object_key:
            raise ForbiddenException(
                message="Bạn không có quyền truy cập tài nguyên thư viện này"
            )

        from app.modules.article.models import Article, ArticleTranslation
        from app.modules.auth.models import User

        user_id = getattr(current_user, "id", None)
        if user_id is not None:
            own_avatar = (
                await db.execute(
                    select(User.id).where(
                        User.id == user_id,
                        User.avatar_id == item.id,
                    )
                )
            ).scalar_one_or_none()
            if own_avatar is not None:
                return item

        role = getattr(current_user, "role", "collaborator")
        if role == "collaborator":
            if user_id is not None and await self.user_uploaded_media(db, item.id, user_id):
                return item
            raise ForbiddenException(
                message="Cộng tác viên chỉ được đọc media do chính mình tải lên"
            )

        obj_key = item.object_key
        translation_match = exists(
            select(ArticleTranslation.id).where(
                ArticleTranslation.article_id == Article.id,
                or_(
                    ArticleTranslation.og_image.contains(obj_key),
                    ArticleTranslation.content.contains(obj_key),
                ),
            )
        )
        article_media_cond = or_(
            Article.thumbnail_object_key == obj_key,
            Article.cover_object_key == obj_key,
            translation_match,
        )

        if role == "faculty_admin":
            allowed = set(getattr(current_user, "allowed_department_ids", None) or [])
            if not allowed:
                raise ForbiddenException(
                    message="Bạn không có quyền truy cập tài nguyên media ngoài phạm vi Khoa"
                )

            faculty_article = (
                await db.execute(
                    select(Article.id)
                    .where(
                        Article.deleted_at.is_(None),
                        Article.department_id.in_(allowed),
                        article_media_cond,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if faculty_article is not None:
                return item

            from app.modules.department.models import Department
            from app.modules.gallery.models import (
                DepartmentGallery,
                DepartmentGalleryItem,
            )
            from app.modules.program.models import (
                Program,
                ProgramDocument,
                ProgramVersion,
            )
            from app.modules.staff.models import Staff

            dept_match = (
                await db.execute(
                    select(Department.id)
                    .where(
                        Department.deleted_at.is_(None),
                        Department.id.in_(allowed),
                        or_(
                            Department.thumbnail_object_key == obj_key,
                            Department.logo_object_key == obj_key,
                            Department.banner_object_key == obj_key,
                        ),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if dept_match is not None:
                return item

            staff_match = (
                await db.execute(
                    select(Staff.id)
                    .where(
                        Staff.deleted_at.is_(None),
                        Staff.department_id.in_(allowed),
                        Staff.avatar_object_key == obj_key,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if staff_match is not None:
                return item

            gallery_match = (
                await db.execute(
                    select(DepartmentGallery.id)
                    .where(
                        DepartmentGallery.deleted_at.is_(None),
                        DepartmentGallery.department_id.in_(allowed),
                        or_(
                            DepartmentGallery.cover_object_key == obj_key,
                            exists(
                                select(DepartmentGalleryItem.id).where(
                                    DepartmentGalleryItem.gallery_id == DepartmentGallery.id,
                                    DepartmentGalleryItem.media_item_id == item.id,
                                )
                            ),
                        ),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if gallery_match is not None:
                return item

            program_match = (
                await db.execute(
                    select(Program.id)
                    .where(
                        Program.deleted_at.is_(None),
                        Program.department_id.in_(allowed),
                        or_(
                            Program.thumbnail_object_key == obj_key,
                            exists(
                                select(ProgramDocument.id)
                                .join(
                                    ProgramVersion,
                                    ProgramDocument.version_id == ProgramVersion.id,
                                )
                                .where(
                                    ProgramVersion.program_id == Program.id,
                                    ProgramDocument.object_key == obj_key,
                                )
                            ),
                        ),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if program_match is not None:
                return item

        raise ForbiddenException(
            message="Bạn không có quyền truy cập tài nguyên media ngoài phạm vi cho phép"
        )

    # ─── Internal Helpers ─────────────────────────────────────────────────────

    async def _get_item_or_raise(
        self, db: AsyncSession, media_id: uuid.UUID
    ) -> MediaItem:
        stmt = select(MediaItem).where(MediaItem.id == media_id)
        result = await db.execute(stmt)
        item = result.scalar_one_or_none()
        if not item:
            raise NotFoundException(
                message="Tài nguyên media không tồn tại",
                error_code="MEDIA_NOT_FOUND",
            )
        return item

    async def _verify_parent_exists_and_is_folder(
        self, db: AsyncSession, parent_id: uuid.UUID
    ) -> None:
        parent = await self._get_item_or_raise(db, parent_id)
        if not parent.is_folder:
            raise BadRequestException(
                message="ID cha được chỉ định phải là một thư mục",
                error_code="NOT_A_DIRECTORY_ERROR",
            )

    async def _collect_descendant_files(
        self, db: AsyncSession, folder_id: uuid.UUID, accumulator: list[MediaItem]
    ) -> None:
        """
        Recursively collects all child file items inside a folder.
        """
        stmt = select(MediaItem).where(MediaItem.parent_id == folder_id)
        result = await db.execute(stmt)
        children = result.scalars().all()
        for child in children:
            if child.is_folder:
                await self._collect_descendant_files(db, child.id, accumulator)
            else:
                accumulator.append(child)

    async def _is_folder_descendant_of(
        self, db: AsyncSession, folder_id: uuid.UUID, ancestor_id: uuid.UUID
    ) -> bool:
        """
        Verifies if 'folder_id' is located inside 'ancestor_id' hierarchy.
        Prevents circular references.
        """
        current_id: uuid.UUID | None = folder_id
        visited: set[uuid.UUID] = set()
        while current_id is not None:
            if current_id == ancestor_id:
                return True
            if current_id in visited:
                return False
            visited.add(current_id)
            stmt = select(MediaItem.parent_id).where(MediaItem.id == current_id)
            result = await db.execute(stmt)
            current_id = result.scalar_one_or_none()
        return False
