"""メールアドレスの入力型。"""

from typing import Annotated

from pydantic import AfterValidator, EmailStr

# 大文字と小文字だけが違うアドレスを、同じ利用者として扱う。
EmailAddress = Annotated[EmailStr, AfterValidator(str.lower)]
