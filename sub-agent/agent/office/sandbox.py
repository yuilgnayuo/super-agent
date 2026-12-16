"""The child process runs a pinned CPython WASI guest, never host Python code."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

IMAGE = Path.home() / ".super-agent" / "wasm" / "python-3.12.0.wasm"
SHA256 = "e5dc5a398b07b54ea8fdb503bf68fb583d533f10ec3f930963e02b9505f7a763"
MAX_OUTPUT = 256 * 1024


def install():
    import base64
    import io
    import tarfile
    import tempfile
    from urllib.request import urlopen

    if IMAGE.is_file() and IMAGE.with_suffix(".LICENSE").is_file() and hashlib.sha256(IMAGE.read_bytes()).hexdigest() == SHA256:
        return
    url = "https://registry.npmjs.org/@antonz/python-wasi/-/python-wasi-3.12.0.tgz"
    with urlopen(url, timeout=60) as response:
        package = response.read(32 << 20)
    expected = "HPAJPGMGRU2eBcXbOfyCnqiTUBrXNGJv0hkXaFXk6TQSRYEP2OVrdHE/JKbR2aTXe+A7uI1n42gVFOVHLGJolw=="
    if hashlib.sha512(package).digest() != base64.b64decode(expected):
        raise ValueError("WASI 软件包摘要不匹配")
    with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as tar:
        image = tar.extractfile("package/dist/python.wasm").read()
        license_text = tar.extractfile("package/LICENSE").read()
    if hashlib.sha256(image).hexdigest() != SHA256:
        raise ValueError("WASI 镜像摘要不匹配")
    IMAGE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=IMAGE.parent, delete=False) as tmp:
        tmp.write(image)
    Path(tmp.name).replace(IMAGE)
    IMAGE.with_suffix(".LICENSE").write_bytes(license_text)


def guest(image, source):
    import wasmtime as wasm
    data = Path(image).read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("WASI 镜像校验失败")
    config = wasm.Config()
    config.consume_fuel = True
    engine = wasm.Engine(config)
    module = wasm.Module(engine, data)
    out, err = bytearray(), bytearray()

    def capture(target):
        def write(part):
            remaining = MAX_OUTPUT + 1 - len(out) - len(err)
            target.extend(part[:max(0, remaining)])
            return len(part)
        return write

    with wasm.Store(engine) as store:
        store.set_limits(memory_size=128 << 20, instances=1, memories=1)
        store.set_fuel(2_000_000_000)
        wasi = wasm.WasiConfig()
        # No preopened directories, inherited descriptors, env or sockets.
        wasi.argv = ["python", "-I", "-S", "-B", "-c", source]
        wasi.stdout_custom = capture(out)
        wasi.stderr_custom = capture(err)
        store.set_wasi(wasi)
        linker = wasm.Linker(engine)
        linker.define_wasi()
        instance = linker.instantiate(store, module)
        try:
            instance.exports(store)["_start"](store)
        except wasm.ExitTrap as exc:
            if exc.code:
                raise ValueError(err.decode("utf8", "replace")[-1500:] or "Python 执行失败") from exc
        except wasm.Trap as exc:
            raise ValueError("沙箱资源用尽或程序异常") from exc
    if len(out) + len(err) > MAX_OUTPUT:
        raise ValueError("输出超过 256 KiB")
    return out.decode("utf8")


async def run_python(code, inputs):
    if not IMAGE.is_file():
        raise ValueError("未安装 WASI 运行时，请运行 python -m agent.office.sandbox install")
    source = "inputs = " + repr(inputs) + "\n" + code
    raw = source.encode()
    if len(raw) > 2 << 20 or "\0" in source:
        raise ValueError("代码及输入超过限制或包含空字符")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(Path(__file__).resolve()), str(IMAGE),
        env={k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME") if k in os.environ},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, _ = await asyncio.wait_for(proc.communicate(raw), timeout=15)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise ValueError("沙箱进程异常退出")
    result = json.loads(output)
    if "error" in result:
        raise ValueError(result["error"])
    return result["stdout"]


if __name__ == "__main__":
    if sys.argv[1:] == ["install"]:
        install()
    else:
        try:
            result = {"stdout": guest(sys.argv[1], sys.stdin.buffer.read().decode())}
        except Exception as exc:
            result = {"error": str(exc)[:1600]}
        print(json.dumps(result))
