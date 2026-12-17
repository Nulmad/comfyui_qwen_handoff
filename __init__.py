"""Two minimal Windows-only ComfyUI nodes for handing GPU memory between
an existing, independently launched llama.cpp server and an image workflow.

No changes are made to llama.cpp or its launch shortcut.
"""
import os
import json
import subprocess
import time
import urllib.request
from pathlib import Path

DEFAULT_SHORTCUT = r"C:\path\to\your\llama-server shortcut.lnk"
DEFAULT_EXE = r"C:\path\to\llama.cpp\build\bin\llama-server.exe"
DEFAULT_URL = "http://127.0.0.1:1249"


def _healthy(url):
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/v1/models", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _start_shortcut_hidden(shortcut_path):
    """Resolve a trusted, user-selected Windows shortcut and launch its command
    without opening a new console. No changes are made to the shortcut.
    """
    # The path is escaped as a PowerShell single-quoted literal, not executed as code.
    quoted = str(shortcut_path).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$link=(New-Object -ComObject WScript.Shell).CreateShortcut('" + quoted + "'); "
        "@{target=$link.TargetPath;arguments=$link.Arguments;cwd=$link.WorkingDirectory} "
        "| ConvertTo-Json -Compress"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    check = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=flags, timeout=20,
    )
    if check.returncode != 0:
        raise RuntimeError("Unable to read shortcut: " + check.stderr.strip())
    try:
        data = json.loads(check.stdout.strip().lstrip('\ufeff'))
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError("Could not parse shortcut settings: " + check.stdout[:250]) from exc
    target = str(data.get("target") or "")
    args = str(data.get("arguments") or "")
    workdir = str(data.get("cwd") or "")
    if not target or not Path(target).is_file():
        raise RuntimeError(f"Shortcut target does not exist: {target!r}")
    # This avoids Explorer/ShellExecute, which creates a visible console window.
    # Keep the shortcut's original arguments verbatim so custom llama.cpp flags
    # are unchanged. This also supports cmd.exe wrappers used by some shortcuts.
    cmdline = subprocess.list2cmdline([target]) + (" " + args if args else "")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    proc = subprocess.Popen(
        cmdline, executable=target, cwd=workdir if workdir and Path(workdir).is_dir() else None,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, startupinfo=startup, close_fds=True,
    )
    print(f"[Qwen GPU Handoff] Launched hidden shortcut target: {Path(target).name} (PID {proc.pid})")
    return proc


class StartQwenThenPrompt:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "prompt": ("STRING", {"multiline": True, "default": "Describe an anime character in detail."}),
            "shortcut_path": ("STRING", {"default": DEFAULT_SHORTCUT}),
            "server_url": ("STRING", {"default": DEFAULT_URL}),
            "startup_timeout_seconds": ("INT", {"default": 180, "min": 10, "max": 600}),
        }}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt",)
    FUNCTION = "run"
    CATEGORY = "Qwen GPU Handoff"

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # Don't skip start check just because text hasn't changed between queues.
        return float("nan")

    def run(self, prompt, shortcut_path, server_url, startup_timeout_seconds):
        if os.name != "nt":
            raise RuntimeError("This workflow helper is for Windows only")
        if _healthy(server_url):
            print("[Qwen GPU Handoff] llama.cpp already available")
            return (prompt,)
        path = Path(shortcut_path)
        if not path.is_file() or path.suffix.lower() != ".lnk":
            raise RuntimeError(f"Missing Windows llama.cpp shortcut: {path}")
        print(f"[Qwen GPU Handoff] Starting: {path}")
        _start_shortcut_hidden(path)
        deadline = time.monotonic() + startup_timeout_seconds
        while time.monotonic() < deadline:
            if _healthy(server_url):
                print("[Qwen GPU Handoff] llama.cpp ready")
                return (prompt,)
            time.sleep(2)
        raise RuntimeError(f"llama.cpp did not become ready at {server_url} within {startup_timeout_seconds}s; check the shortcut target and launch arguments (console output is hidden)")


class StopQwenThenImage:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "generated_prompt": ("STRING", {"forceInput": True}),
            "server_port": ("INT", {"default": 1249, "min": 1, "max": 65535}),
            "expected_executable": ("STRING", {"default": DEFAULT_EXE}),
        }}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt_after_unload",)
    FUNCTION = "run"
    CATEGORY = "Qwen GPU Handoff"

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def run(self, generated_prompt, server_port, expected_executable):
        try:
            import psutil
        except ImportError as e:
            raise RuntimeError("Missing psutil in ComfyUI Python. Install it in ComfyUI Desktop's terminal: uv pip install psutil") from e
        expected = os.path.normcase(os.path.abspath(expected_executable))
        candidate_pids = set()
        for connection in psutil.net_connections(kind="tcp"):
            if (connection.status == psutil.CONN_LISTEN and connection.laddr and
                    connection.laddr.port == server_port and connection.pid is not None):
                candidate_pids.add(connection.pid)
        if not candidate_pids:
            print(f"[Qwen GPU Handoff] No server listening on port {server_port}; continuing")
            return (generated_prompt,)
        if len(candidate_pids) != 1:
            raise RuntimeError(f"More than one process appears to listen on port {server_port}: {candidate_pids}; refusing to stop")
        pid = next(iter(candidate_pids))
        p = psutil.Process(pid)
        actual = os.path.normcase(os.path.abspath(p.exe()))
        if actual != expected:
            raise RuntimeError(f"Refusing to stop PID {pid}: expected {expected!r}, found {actual!r}")
        print(f"[Qwen GPU Handoff] Stopping confirmed llama-server PID {pid} on port {server_port}")
        p.terminate()
        try:
            p.wait(timeout=15)
        except psutil.TimeoutExpired:
            raise RuntimeError(f"llama-server PID {pid} did not stop in 15s. Not continuing to image generation; please inspect manually")
        # Give the process exit and CUDA context teardown a moment.
        time.sleep(1)
        print("[Qwen GPU Handoff] llama-server exited; passing prompt to image encoder")
        return (generated_prompt,)


class QwenGatedCheckpointLoader:
    """Delay checkpoint loading until the upstream Qwen stop node returns.

    This class is deliberately a replacement for CheckpointLoaderSimple. A
    STRING input is required so ComfyUI's dependency scheduler cannot execute
    this loader while llama.cpp is still generating.
    """
    @classmethod
    def INPUT_TYPES(cls):
        import folder_paths
        return {"required": {
            "prompt_after_unload": ("STRING", {"forceInput": True}),
            "ckpt_name": (folder_paths.get_filename_list("checkpoints"),),
        }}

    RETURN_TYPES = ("MODEL", "CLIP", "VAE", "STRING")
    RETURN_NAMES = ("MODEL", "CLIP", "VAE", "prompt")
    FUNCTION = "load_checkpoint"
    CATEGORY = "Qwen GPU Handoff"

    def load_checkpoint(self, prompt_after_unload, ckpt_name):
        import folder_paths
        import comfy.sd
        ckpt_path = folder_paths.get_full_path_or_raise("checkpoints", ckpt_name)
        print("[Qwen GPU Handoff] Qwen stopped: now loading checkpoint", ckpt_name)
        result = comfy.sd.load_checkpoint_guess_config(
            ckpt_path, output_vae=True, output_clip=True,
            embedding_directory=folder_paths.get_folder_paths("embeddings")
        )
        if len(result) < 3:
            raise RuntimeError(f"Checkpoint loader returned {len(result)} values; expected at least 3")
        model, clip, vae = result[:3]
        return (model, clip, vae, prompt_after_unload)



def _llm_party_history_dir():
    # Use the installed LLM Party directory, not ComfyUI's general output folder.
    import folder_paths
    return Path(folder_paths.base_path) / "custom_nodes" / "comfyui_llm_party" / "temp"


def _latest_assistant_text(data):
    """Extract the final assistant response from an LLM Party conversation.
    Support message lists and common wrapper formats; do not guess from
    unrelated metadata fields.
    """
    if isinstance(data, list):
        for entry in reversed(data):
            if isinstance(entry, dict) and entry.get("role") == "assistant":
                content = entry.get("content")
                if isinstance(content, str) and content.strip():
                    return content
                if isinstance(content, list):
                    parts = [
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict) and part.get("type") == "text"
                    ]
                    joined = "".join(parts).strip()
                    if joined:
                        return joined
        return None
    if isinstance(data, dict):
        for field in ("history", "messages", "conversation", "chat_history", "data"):
            if field in data:
                text = _latest_assistant_text(data[field])
                if text:
                    return text
    return None


class QwenReadLLMPartyHistoryPrompt:
    """Read existing LLM Party conversation JSON without writing another file."""
    @classmethod
    def INPUT_TYPES(cls):
        history_dir = _llm_party_history_dir()
        filenames = sorted(
            (path.name for path in history_dir.glob("*.json") if path.is_file()),
            reverse=True,
        ) if history_dir.is_dir() else []
        return {"required": {
            "history_file": (["(newest updated JSON)"] + filenames,),
        }}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt",)
    FUNCTION = "read"
    CATEGORY = "Qwen GPU Handoff"

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # Read actual file content on each requested regeneration.
        return float("nan")

    def read(self, history_file):
        history_dir = _llm_party_history_dir()
        if not history_dir.is_dir():
            raise RuntimeError(f"LLM Party history directory not found: {history_dir}")
        if history_file == "(newest updated JSON)":
            choices = sorted(
                (p for p in history_dir.glob("*.json") if p.is_file()),
                key=lambda p: (p.stat().st_mtime_ns, p.name),
                reverse=True,
            )
            if not choices:
                raise RuntimeError(f"No LLM Party history JSON found in {history_dir}; first run Qwen with memory enabled")
            path = choices[0]
        else:
            if Path(history_file).name != history_file or not history_file.lower().endswith(".json"):
                raise RuntimeError("Invalid LLM Party history filename")
            path = history_dir / history_file
        if not path.is_file():
            raise RuntimeError(f"LLM Party history JSON missing: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise RuntimeError(f"Could not read LLM Party history JSON: {path}: {exc}") from exc
        prompt = _latest_assistant_text(data)
        if not prompt:
            raise RuntimeError(
                f"No assistant message found in {path.name}. "
                "Select the same JSON as API LLM general link > historical_record, "
                "and ensure that the conversation was saved."
            )
        print(f"[Qwen GPU Handoff] Reusing latest assistant response from LLM Party: {path.name}")
        return (prompt,)



import re

# Matches a section label at the start of a line, tolerating markdown decoration:
#   POSITIVE:   Negative prompt:   **Negative:**   ### Positive prompt:
_SECTION_RE = re.compile(
    r"^[ \t>*_#`-]*(positive|negative)(?:[ \t]+prompt)?[ \t]*[*_`]*[ \t]*[:：][ \t]*[*_`]*[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)

def _split_positive_negative(text):
    """Return (positive, negative, found_markers) from an LLM reply."""
    # Drop code-fence lines such as ``` or ```text.
    cleaned = re.sub(r"^[ \t]*```.*$", "", str(text or ""), flags=re.MULTILINE).strip()
    matches = list(_SECTION_RE.finditer(cleaned))
    if not matches:
        return cleaned, "", False
    sections = {}
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(cleaned)
        body = cleaned[match.end():end].strip().strip("*_` \t\r\n")
        body = " ".join(body.split())  # one line, single spaces
        sections.setdefault(match.group(1).lower(), body)
    return sections.get("positive", ""), sections.get("negative", ""), True


def _merge_tags(*parts):
    """Join comma-separated tag lists, dropping empty and duplicate tags."""
    seen, out = set(), []
    for part in parts:
        for tag in str(part or "").split(","):
            tag = tag.strip()
            key = tag.lower()
            if tag and key not in seen:
                seen.add(key)
                out.append(tag)
    return ", ".join(out)


class QwenSplitPositiveNegative:
    """Split an LLM reply written as 'POSITIVE: ...' / 'NEGATIVE: ...' into two prompts.

    Place it after the gated checkpoint loader's prompt output so that it works
    for both the live Qwen branch and the saved-history reuse branch.
    """
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "text": ("STRING", {"forceInput": True}),
            "require_negative": ("BOOLEAN", {"default": False}),
        }}

    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("positive", "negative")
    FUNCTION = "split"
    CATEGORY = "Qwen GPU Handoff"

    def split(self, text, require_negative):
        positive, llm_negative, found = _split_positive_negative(text)
        if not found:
            print("[Qwen GPU Handoff] No POSITIVE:/NEGATIVE: labels found; using whole reply as positive")
        if not positive:
            raise RuntimeError(
                "No positive prompt found in the LLM reply. Ask the LLM to answer as\n"
                "POSITIVE: <tags>\nNEGATIVE: <tags>\nReply was: " + str(text)[:300]
            )
        if require_negative and not llm_negative:
            raise RuntimeError("The LLM reply has no NEGATIVE: section. Reply was: " + str(text)[:300])
        negative = _merge_tags(llm_negative)
        print(f"[Qwen GPU Handoff] Positive: {positive[:120]}")
        print(f"[Qwen GPU Handoff] Negative: {negative[:120]}")
        # "ui" is shown on the node by js/split_preview.js; "result" feeds the outputs.
        return {
            "ui": {"positive_text": [positive], "negative_text": [negative]},
            "result": (positive, negative),
        }


# Front-end script that displays the generated prompts on the Split node.
WEB_DIRECTORY = "./js"

NODE_CLASS_MAPPINGS = {
    "QwenStartBeforePrompt": StartQwenThenPrompt,
    "QwenStopBeforeImage": StopQwenThenImage,
    "QwenGatedCheckpointLoader": QwenGatedCheckpointLoader,
    "QwenReadLLMPartyHistoryPrompt": QwenReadLLMPartyHistoryPrompt,
    "QwenSplitPositiveNegative": QwenSplitPositiveNegative,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "QwenStartBeforePrompt": "Qwen — Start Server + Prompt",
    "QwenStopBeforeImage": "Qwen — Stop Server + Pass Prompt",
    "QwenGatedCheckpointLoader": "Qwen — Checkpoint Loader After Unload",
    "QwenReadLLMPartyHistoryPrompt": "Qwen — Read LLM Party Last Response",
    "QwenSplitPositiveNegative": "Qwen — Split Positive / Negative",
}
