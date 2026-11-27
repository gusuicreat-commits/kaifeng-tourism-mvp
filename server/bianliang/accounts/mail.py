import json
import os
from pathlib import Path
import tempfile
from typing import Protocol
from uuid import uuid4


class Mailer(Protocol):
    def send(self, recipient: str, subject: str, body: str, link: str) -> None: ...
    def erase_recipient(self, recipient: str) -> None: ...


class DevelopmentMailbox:
    def __init__(self, directory: Path):
        self.directory = directory

    def erase_recipient(self, recipient: str) -> None:
        for path in self.directory.glob('*.json'):
            try:
                if not path.is_symlink() and json.loads(path.read_text(encoding='utf-8')).get('to') == recipient:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue

    def send(self, recipient: str, subject: str, body: str, link: str) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, encoding="utf-8", delete_on_close=False) as mail:
            json.dump({"to": recipient, "subject": subject, "body": f"{body}\n{link}", "link": link}, mail, ensure_ascii=False)
            mail.close()
            os.link(mail.name, self.directory / f"{uuid4()}.json")
