"""Opt-in Codex registration after install.ps1 has provisioned the local runtime."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid

NAME = "jianying-ai"
SKILL = "jianying-ai-editor"
ROOT = Path(__file__).resolve().parent
STAMP = ".jianying-installed"
BEGIN = "# BEGIN jianying-ai "
END = "# END jianying-ai"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def merge(original, snippet):
    existing = tomllib.loads(original)
    entry = tomllib.loads(snippet)["mcp_servers"][NAME]
    servers = existing.setdefault("mcp_servers", {})
    if NAME in servers:
        if servers[NAME] == entry:
            return original
        prefix, marker, rest = original.partition(BEGIN)
        checksum, _, rest = rest.partition("\n")
        previous, stop, suffix = rest.partition(END)
        if not marker or not stop or digest(previous) != checksum:
            raise ValueError("已有自定义 jianying-ai 配置，请按 README 合并，原文件未修改")
        original = prefix + suffix
    body = snippet.strip() + "\n"
    result = original + ("\n" if original else "") + BEGIN + digest(body) + "\n" + body + END + "\n"
    servers[NAME] = entry
    if tomllib.loads(result) != existing:
        raise ValueError("合并会改变其他配置，已停止")
    return result


def fingerprint(folder):
    files = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in folder.rglob("*") if p.is_file() and p != folder / STAMP}
    return digest(json.dumps(files, sort_keys=True))


def register(config, skills, source, snippet):
    raw = config.read_bytes() if config.exists() else b""
    original = raw.decode("utf-8-sig")
    merged = merge(original, snippet)
    target = skills / SKILL
    if not (source / "SKILL.md").is_file():
        raise ValueError("仓库缺少 SKILL.md")
    if target.is_symlink() or target.is_junction():
        if target.resolve() != source.resolve():
            raise ValueError(f"已有 Skill 链接，请核对 {target}")
    signature = fingerprint(source)
    current = fingerprint(target) if target.exists() else None
    if current and current != signature:
        stamp = target / STAMP
        if not stamp.is_file() or stamp.read_text() != current:
            raise ValueError(f"保留已修改的 Skill，请按 README 合并 {target}")
    config.parent.mkdir(parents=True, exist_ok=True)
    skills.mkdir(parents=True, exist_ok=True)
    backups = []
    if current != signature:
        with tempfile.TemporaryDirectory(dir=skills) as tmp:
            staged = shutil.copytree(source, Path(tmp) / SKILL)
            (staged / STAMP).write_text(signature)
            if current:
                backup = skills.parent / "jianying-backups" / uuid.uuid4().hex
                backup.parent.mkdir(exist_ok=True)
                target.rename(backup)
                backups.append(str(backup))
            try:
                staged.rename(target)
            except OSError:
                if current:
                    backup.rename(target)
                raise
    if merged != original:
        with tempfile.TemporaryDirectory(dir=config.parent) as tmp:
            staged = Path(tmp) / "config.toml"
            if config.exists():
                if config.read_bytes() != raw:
                    raise ValueError("配置已被其他进程修改，请重试")
                backup = config.with_name(f"config.toml.{uuid.uuid4().hex}.bak")
                shutil.copy2(config, backup)
                backups.append(str(backup))
                shutil.copy2(config, staged)
            staged.write_bytes(merged.encode("utf-8"))
            staged.replace(config)
    return {"config": str(config), "skill": str(target), "backups": backups,
            "config_changed": merged != original, "skill_changed": current != signature}


def main():
    runtime = Path(os.environ["JIANYING_RUNTIME_HOME"]).resolve()
    snippet = (runtime / "codex-mcp.toml").read_text(encoding="utf-8")
    entry = tomllib.loads(snippet)["mcp_servers"][NAME]
    stdio = runtime / "mcp-stdio.json"
    server = json.loads(stdio.read_text(encoding="utf-8"))["mcpServers"][NAME]
    if (server != {k: entry[k] for k in ("command", "args", "env")}
            or Path(server["command"]) != Path(sys.executable) or server["args"] != ["-m", "jianying_ai_mcp"]):
        raise ValueError("运行时与配置不匹配，请重新执行 install.ps1 -Codex")
    response = subprocess.check_output(
        [sys.executable, "-m", "jianying_ai_mcp", "call", "get_jianying_capabilities",
         "--config", str(stdio), "--timeout", "60"], encoding="utf-8", timeout=120)
    data = json.loads(response)
    draft = data["paths"]["draft_root"]
    asr = data["installation"]["local_asr"]["ready"]
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    result = register(home / "config.toml", Path.home() / ".agents/skills", ROOT / "skills" / SKILL, snippet)
    print(json.dumps(dict(result, stdio_ok=True, draft_root=draft, local_asr_ready=asr,
                          host_verification="重新加载客户端，检查 MCP 与 Skill"), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
