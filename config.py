"""Configuration contains secrets; never print Settings or environment values."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


class ConfigError(Exception):
    pass


def load_env(path=ROOT / '.env'):
    """Small literal .env reader: no interpolation, execution or overwriting env."""
    if not path.exists():
        return
    if path.stat().st_size > 16384:
        raise ConfigError('Файл .env слишком большой.')
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key.strip()):
            raise ConfigError('Некорректный формат .env.')
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


@dataclass(repr=False, frozen=True)
class Settings:
    openai_key: str = field(repr=False, default='')
    vk_token: str = field(repr=False, default='')
    group_id: int = 0
    model: str = 'gpt-5.4-mini-2026-03-17'
    version: str = '5.199'
    demo: bool = True

    @classmethod
    def read(cls, require_openai=False, require_vk=False):
        load_env()
        raw_group = os.getenv('VK_GROUP_ID', '')
        if raw_group and (not raw_group.isdigit() or int(raw_group) <= 0):
            raise ConfigError('VK_GROUP_ID должен быть положительным числом без club и минуса.')
        model = os.getenv('OPENAI_MODEL', cls.model)
        version = os.getenv('VK_API_VERSION', cls.version)
        demo = os.getenv('DEMO_MODE', 'true').lower()
        if demo not in ('true', 'false'):
            raise ConfigError('DEMO_MODE: только true или false.')
        if not re.fullmatch(r'[a-zA-Z0-9._-]{1,100}', model):
            raise ConfigError('Некорректное имя модели.')
        if not re.fullmatch(r'5\.\d{1,3}', version):
            raise ConfigError('Некорректная версия VK API.')
        obj = cls(os.getenv('OPENAI_API_KEY', ''), os.getenv('VK_ACCESS_TOKEN', ''),
                  int(raw_group or 0), model, version, demo == 'true')
        if require_openai and not obj.openai_key.strip():
            raise ConfigError('Заполните OPENAI_API_KEY в .env.')
        if require_vk and (not obj.vk_token.strip() or not obj.group_id):
            raise ConfigError('Заполните VK_ACCESS_TOKEN и VK_GROUP_ID в .env.')
        return obj
