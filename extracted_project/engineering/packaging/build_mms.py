"""Build the bundled libiec61850 shared library from its included source."""

from argparse import ArgumentParser
from pathlib import Path
import shlex
import subprocess
import tarfile


SOURCE = Path(__file__).resolve().parents[1]
LIB_VERSION = "1.6.2.1"


def replace_once(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f"Unexpected upstream contents in {path}.")
    path.write_text(text.replace(old, new))


def build_options(arch, zig, build):
    if not zig:
        if arch == "native":
            return []
        return ["-A", "x64" if arch == "amd64" else "Win32"]
    if arch == "native":
        raise ValueError("The Zig route cross-compiles amd64 and x86 Windows DLLs.")
    target = {"amd64": "x86_64-windows-gnu", "x86": "x86-windows-gnu"}[arch]
    wrappers = build / "wrappers"
    wrappers.mkdir(parents=True)
    variables = {
        "cc": "CMAKE_C_COMPILER", "c++": "CMAKE_CXX_COMPILER",
        "ar": "CMAKE_AR", "ranlib": "CMAKE_RANLIB",
    }
    cmake_options = ["-DCMAKE_SYSTEM_NAME=Windows", "-DRELAY_ARCHIVE_SKIP_RC=ON"]
    for tool, variable in variables.items():
        wrapper = wrappers / tool
        args = [str(zig.resolve()), tool]
        if tool in {"cc", "c++"}:
            args += ["-target", target]
        wrapper.write_text("#!/bin/sh\nexec " + shlex.join(args) + ' "$@"\n')
        wrapper.chmod(0o755)
        cmake_options.append(f"-D{variable}={wrapper}")
    return cmake_options


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=("amd64", "x86", "native"), default="native")
    parser.add_argument("--work", type=Path, required=True, help="A new build directory")
    parser.add_argument("--cmake", default="cmake")
    parser.add_argument("--zig", type=Path, help="Zig binary for cross-compilation from Linux")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    with tarfile.open(SOURCE / "third-party" / f"libiec61850-v{LIB_VERSION}.tar.gz") as archive:
        archive.extractall(work, filter="data")
    upstream = work / f"libiec61850-{LIB_VERSION}"
    replace_once(upstream / "config" / "stack_config.h.cmake",
                 "#define MMS_OBTAIN_FILE_SERVICE 1", "#define MMS_OBTAIN_FILE_SERVICE 0")
    replace_once(upstream / "src" / "mms" / "iso_mms" / "server" / "mms_server_connection.c",
                 "    mmsServerConnection_stopFileUploadTasks(self);",
                 "#if (MMS_OBTAIN_FILE_SERVICE == 1)\n    mmsServerConnection_stopFileUploadTasks(self);\n#endif")
    # FileOpen may omit the optional timestamp. Normalize it before parsing
    # so the client cannot compare an unspecified value with FileDirectory.
    client_files = upstream / "src" / "mms" / "iso_mms" / "client" / "mms_client_files.c"
    open_response = (
        "mmsMsg_parseFileOpenResponse(uint8_t* buffer, int bufPos, int maxBufPos, int32_t* frsmId, uint32_t* fileSize,\n"
        "                             uint64_t* lastModified)\n"
        "{\n"
    )
    replace_once(client_files, open_response,
                 open_response + "    if (lastModified != NULL)\n        *lastModified = 0;\n\n")
    replace_once(upstream / "src" / "CMakeLists.txt",
                 "if ( WIN32 )\n\t# Adding RC", "if ( WIN32 AND NOT RELAY_ARCHIVE_SKIP_RC )\n\t# Adding RC")
    compiled = work / "compiled"
    subprocess.run([
        args.cmake, "-S", str(upstream), "-B", str(compiled), "-DCMAKE_BUILD_TYPE=Release",
        "-DBUILD_EXAMPLES=OFF", "-DCONFIG_IEC61850_L2_GOOSE=OFF", "-DCONFIG_IEC61850_L2_SMV=OFF",
        "-DCONFIG_IEC61850_R_GOOSE=OFF", "-DCONFIG_IEC61850_R_SMV=OFF", "-DCONFIG_IEC61850_LOG_SERVICE=OFF",
        "-DCONFIG_IEC61850_SNTP_CLIENT=OFF", *build_options(args.arch, args.zig, work),
    ], check=True)
    subprocess.run([args.cmake, "--build", str(compiled), "--target", "iec61850-shared",
                    "--config", "Release", "--parallel", "4"], check=True)


if __name__ == "__main__":
    main()
