from __future__ import annotations

import os
from dataclasses import dataclass, field

import yaml


@dataclass
class PrinterConfig:
    name: str
    host: str
    serial: str
    access_code: str


@dataclass
class Config:
    spoolman_url: str = "http://localhost:7912"
    spoolman_public_url: str | None = None
    dumps_dir: str = "/dumps"
    data_dir: str = "/data"
    dist_dir: str = "/dist"
    fetch_3mf: bool = True
    auto_create_bambu_spools: bool = True
    dump_library_url: str = "https://github.com/queengooborg/Bambu-Lab-RFID-Library.git"
    dump_library_auto_download: bool = True
    printers: list[PrinterConfig] = field(default_factory=list)


def load_config() -> Config:
    path = os.environ.get("CONFIG_PATH", "/config/config.yaml")
    raw: dict = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    printers = []
    for p in raw.get("printers") or []:
        printers.append(
            PrinterConfig(
                name=str(p.get("name") or p["serial"]),
                host=str(p["host"]),
                serial=str(p["serial"]).strip(),
                access_code=str(p["access_code"]).strip(),
            )
        )

    # A single printer can also come from the environment (handy for an Arcane/compose .env).
    env = os.environ
    if not printers and env.get("PRINTER_HOST") and env.get("PRINTER_SERIAL") and env.get("PRINTER_ACCESS_CODE"):
        printers.append(
            PrinterConfig(
                name=env.get("PRINTER_NAME") or env["PRINTER_SERIAL"],
                host=env["PRINTER_HOST"].strip(),
                serial=env["PRINTER_SERIAL"].strip(),
                access_code=env["PRINTER_ACCESS_CODE"].strip(),
            )
        )

    spoolman_url = (os.environ.get("SPOOLMAN_URL") or raw.get("spoolman_url") or Config.spoolman_url).rstrip("/")
    return Config(
        spoolman_url=spoolman_url,
        spoolman_public_url=(raw.get("spoolman_public_url") or os.environ.get("SPOOLMAN_PUBLIC_URL") or spoolman_url).rstrip("/"),
        dumps_dir=os.environ.get("DUMPS_DIR", raw.get("dumps_dir", Config.dumps_dir)),
        data_dir=os.environ.get("DATA_DIR", raw.get("data_dir", Config.data_dir)),
        dist_dir=os.environ.get("DIST_DIR", Config.dist_dir),
        fetch_3mf=bool(raw.get("fetch_3mf", True)),
        auto_create_bambu_spools=bool(raw.get("auto_create_bambu_spools", True)),
        dump_library_url=str(raw.get("dump_library_url", Config.dump_library_url) or ""),
        dump_library_auto_download=bool(raw.get("dump_library_auto_download", True)),
        printers=printers,
    )
