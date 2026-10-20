"""Limits for importing doctors' files. Apps fill this from their settings."""

from pydantic import BaseModel, ConfigDict, Field

MB = 1024 * 1024


class ImportLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    xlsx_max_bytes: int = Field(5 * MB, gt=0)
    xlsx_max_uncompressed_bytes: int = Field(50 * MB, gt=0)
    images_zip_max_bytes: int = Field(50 * MB, gt=0)
    images_zip_max_entries: int = Field(500, gt=0)
    images_max_total_bytes: int = Field(100 * MB, gt=0)
    image_max_bytes: int = Field(5 * MB, gt=0)
    image_max_pixels: int = Field(16_000_000, gt=0)
    max_rows_per_sheet: int = Field(1000, gt=0)
    text_max_chars: int = Field(2000, gt=0)
    option_max_chars: int = Field(300, gt=0)
