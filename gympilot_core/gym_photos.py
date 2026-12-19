"""Gym profile photos.

The image is uploaded to the gym owner's own Google Drive, in  GymPilot/<gym>/image/.
GymPilot's database keeps one row per upload (Drive link + date + uploader), so the
project owner can trace which photo was uploaded, when, and where it is stored.
"""
import re
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select, update

from app import IST, cur, owner
from . import drive as drive_mod, drive_core as core
from .audit import record_audit
from .database import get_db, now
from .growth import image_type
from .models import DriveConnection, GymPhoto, User

router = APIRouter()
MAX_BYTES = 5 * 1024 * 1024
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def view(photo):
    return {
        "id": photo.id,
        "uploaded_at": (photo.uploaded_at + IST).strftime("%d %b %Y, %I:%M %p"),
        "uploaded_by": photo.uploaded_by,
        "file_name": photo.file_name,
        "drive_url": photo.drive_url,
        "is_current": photo.is_current,
    }


def safe_stem(filename):
    stem = (filename or "photo").rsplit(".", 1)[0]
    return re.sub(r"[^\w\-]+", "_", stem).strip("_")[:40] or "photo"


@router.post("/profile/photo")
async def upload_photo(file: UploadFile = File(...), gym=Depends(owner), usr: User = Depends(cur),
                       db=Depends(get_db)):
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(400, "Photo must be under 5 MB")
    mime = image_type(data)
    if not mime:
        raise HTTPException(400, "Use a PNG, JPEG or WebP photo")
    connection = db.scalar(select(DriveConnection).where(DriveConnection.gym_id == gym.id))
    if not connection or connection.status != "CONNECTED":
        raise HTTPException(409, "Connect Google Drive first (Integrations) so the photo can be saved to your Drive")

    stamp = (now() + IST).strftime("%Y%m%d-%H%M%S")
    file_name = f"{stamp}_{safe_stem(file.filename)}.{EXTENSIONS[mime]}"
    try:
        drive = drive_mod.client(db, connection)
        root = drive_mod.folder(db, drive, gym.id, "root", "GymPilot", None)
        gym_folder = drive_mod.folder(db, drive, gym.id, "gym", core.folder_name(gym.name), root)
        image_folder = drive_mod.folder(db, drive, gym.id, "image", "image", gym_folder)
        item = drive.upload_new(f"g{gym.id}:photo:{uuid.uuid4().hex}", file_name, image_folder, data, mime)
    except core.DriveError as error:
        raise HTTPException(502, str(error))

    db.execute(update(GymPhoto).where(GymPhoto.gym_id == gym.id).values(is_current=False))
    photo = GymPhoto(gym_id=gym.id, uploaded_by=usr.email, file_name=file_name,
                     drive_file_id=item["id"], drive_url=item.get("webViewLink", ""),
                     mime=mime, size_bytes=len(data), is_current=True, uploaded_at=now())
    db.add(photo)
    db.flush()
    record_audit(db, actor=usr, gym_id=gym.id, action="GYM_PHOTO_UPLOADED", entity="gym_photo",
                 entity_id=photo.id, after={"file_name": file_name, "drive_url": photo.drive_url})
    db.commit()
    return view(photo)


@router.get("/profile/photos")
def photo_history(gym=Depends(owner), db=Depends(get_db)):
    return [view(p) for p in db.scalars(select(GymPhoto).where(GymPhoto.gym_id == gym.id)
                                        .order_by(GymPhoto.id.desc()))]
