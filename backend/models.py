from pydantic import BaseModel, Field
from typing import List


class GenerateRequest(BaseModel):
    mcu_name: str = Field(..., description="Filename of the SVD without extension")
    prompt: str = Field(..., description="User's firmware generation instruction")
    max_retries: int = Field(default=3, ge=1, le=5)


class AttemptLog(BaseModel):
    attempt: int
    passed: bool
    errors: List[str]
    generated_code: str
    # new (optional, so the existing frontend keeps working)
    warnings: List[str] = Field(default_factory=list)
    decoded: List[str] = Field(default_factory=list)


class GenerateResponse(BaseModel):
    mcu_name: str
    success: bool
    final_code: str
    total_attempts: int
    logs: List[AttemptLog]
    extracted_peripherals_count: int
    # new
    device: str = ""
    header_code: str = ""          # svd_device.h generated for exactly the code above
    warnings: List[str] = Field(default_factory=list)
    decoded: List[str] = Field(default_factory=list)


class VerifyRequest(BaseModel):
    mcu_name: str = Field(..., description="Filename of the SVD without extension")
    code: str = Field(..., min_length=1, max_length=200_000, description="C firmware to check")


class VerifyResponse(BaseModel):
    mcu_name: str
    device: str
    passed: bool
    errors: List[str]
    warnings: List[str]
    decoded: List[str]
    notes: List[str]
    header_code: str
