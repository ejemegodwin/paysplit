from datetime import date

from pydantic import BaseModel, EmailStr, Field, field_validator


def _validate_password(value: str) -> str:
    if not any(c.islower() for c in value) or not any(c.isupper() for c in value):
        raise ValueError("Password must include upper- and lowercase letters")
    if not any(c.isdigit() for c in value) or not any(not c.isalnum() for c in value):
        raise ValueError("Password must include a number and a symbol")
    return value


class UserRegister(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    _password_policy = field_validator("password")(_validate_password)

    @field_validator("first_name", "last_name")
    @classmethod
    def trim_and_require_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be blank")
        return value


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    email_verified: bool = False


class EmailRequest(BaseModel):
    email: EmailStr


class EmailChangeRequest(BaseModel):
    new_email: EmailStr
    current_password: str = Field(min_length=1, max_length=128)


class TokenRequest(BaseModel):
    token: str = Field(min_length=32, max_length=200)


class PasswordResetRequest(TokenRequest):
    new_password: str = Field(min_length=8, max_length=128)

    _password_policy = field_validator("new_password")(_validate_password)


class ProfileUpdate(BaseModel):
    country: str = Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    phone_number: str = Field(min_length=8, max_length=16, pattern=r"^\+[1-9][0-9]{7,14}$")
    expected_salary_day: int | None = Field(default=None, ge=1, le=31)


class UserResponse(BaseModel):
    id: int
    first_name: str
    last_name: str
    email: EmailStr
    is_active: bool
    email_verified: bool
    is_kyc_verified: bool
    country: str | None = None
    phone_number: str | None = None
    expected_salary_day: int | None = None

    model_config = {"from_attributes": True}


class RegistrationResponse(UserResponse):
    verification_email_sent: bool


class SalaryScheduleResponse(BaseModel):
    expected_salary_day: int | None
    next_expected_salary_date: date | None
    next_expected_split_date: date | None
    is_estimate: bool = True
