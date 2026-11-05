#!/usr/bin/env python3
"""Builds clide.jar without Ant: javac + zipfile, from Python's standard library.

It does what `ant dist` does (see build.xml, which stays the reference and the
way to run clide's own unit tests): compiles src/main/java against the JUnit
platform / luajava jars of lib/, then packs one fat jar holding the compiled
classes, every jar of lib/ exploded (minus the ones the JUnit platform already
provides... see FATJAR_REDUNDANT), the jdtls archive under resource/, and the
whole JUnit jars clide hands to a target project under resource/vendor-junit/.

Needs only a JDK (`javac` on PATH). start_clide.py calls ensure_jar() so that
nothing has to be built by hand; it can also be run directly:

    python3 build_clide.py            build clide.jar if missing or out of date
    python3 build_clide.py --force    rebuild it anyway
"""

import fnmatch
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src" / "main" / "java"
LIB_DIR = ROOT / "lib"
BUILD_DIR = ROOT / "build"
CLASSES_DIR = BUILD_DIR / "classes"
JAR_FILE = ROOT / "clide.jar"
JDTLS_ZIP = ROOT / "jdt-language-server-latest.zip"
MAIN_CLASS = "clide.Main"
JAVA_RELEASE = "21"

# Same lists as build.xml's main.compile.classpath, fatjar.redundant.jars and
# junit.vendor.jars - keep them in sync by hand.
COMPILE_JARS = [
	"junit-platform-launcher-*.jar", "junit-platform-engine-*.jar", "junit-platform-commons-*.jar",
	"opentest4j-*.jar", "apiguardian-api-*.jar", "luajava-*.jar", "lua51-*.jar",
	"jnigen-loader-*.jar", "jnigen-commons-*.jar", "jspecify-*.jar",
]
COMPILE_EXCLUDED = ["lua51-platform-*.jar"]
FATJAR_REDUNDANT = [
	"junit-jupiter-*.jar", "junit-platform-commons-*.jar", "junit-platform-engine-*.jar",
	"junit-platform-launcher-*.jar", "opentest4j-*.jar", "apiguardian-api-*.jar",
]
VENDOR_JUNIT_JARS = [
	"junit-platform-console-standalone-*.jar", "junit-pioneer-*.jar", "xmlunit-core-*.jar",
]


def matching(names: List[str], patterns: List[str]) -> List[str]:
	return [n for n in names if any(fnmatch.fnmatch(n, p) for p in patterns)]


def lib_jars() -> List[str]:
	return sorted(p.name for p in LIB_DIR.glob("*.jar"))


def inputs_newest_mtime() -> float:
	paths = list(SRC_DIR.rglob("*.java")) + list(LIB_DIR.glob("*.jar")) + [JDTLS_ZIP, Path(__file__)]
	return max(p.stat().st_mtime for p in paths if p.exists())


def is_up_to_date() -> bool:
	return JAR_FILE.is_file() and JAR_FILE.stat().st_mtime >= inputs_newest_mtime()


def compile_main() -> None:
	javac = shutil.which("javac")
	if javac is None:
		sys.exit("build_clide.py: no 'javac' on PATH - a JDK 21 (not just a JRE) is needed to build clide.")
	shutil.rmtree(CLASSES_DIR, ignore_errors=True)
	CLASSES_DIR.mkdir(parents=True)
	names = lib_jars()
	classpath = os.pathsep.join(
		str(LIB_DIR / n)
		for n in matching(names, COMPILE_JARS) if n not in matching(names, COMPILE_EXCLUDED)
	)
	sources = sorted(str(p) for p in SRC_DIR.rglob("*.java"))
	argfile = BUILD_DIR / "sources.txt"
	argfile.write_text("\n".join('"%s"' % s.replace("\\", "/") for s in sources), encoding="utf-8")
	command = [javac, "-encoding", "UTF-8", "--release", JAVA_RELEASE, "-g", "-nowarn",
			"-cp", classpath, "-d", str(CLASSES_DIR), "@" + str(argfile)]
	print(f"build_clide.py: compiling {len(sources)} source files ...", flush=True)
	result = subprocess.run(command)
	if result.returncode != 0:
		sys.exit("build_clide.py: javac failed (see above).")


def pack_jar() -> None:
	if not JDTLS_ZIP.is_file():
		sys.exit(f"build_clide.py: cannot find {JDTLS_ZIP.name} next to this script.")
	names = lib_jars()
	redundant = matching(names, FATJAR_REDUNDANT)
	services: Dict[str, bytearray] = {}
	seen = set()
	tmp = JAR_FILE.with_suffix(".jar.tmp")

	def add_bytes(jar: zipfile.ZipFile, name: str, data: bytes) -> None:
		if name not in seen:
			seen.add(name)
			jar.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)

	with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as jar:
		jar.writestr("META-INF/MANIFEST.MF",
				f"Manifest-Version: 1.0\r\nMain-Class: {MAIN_CLASS}\r\nMulti-Release: true\r\n\r\n")
		seen.add("META-INF/MANIFEST.MF")

		for path in sorted(CLASSES_DIR.rglob("*")):
			if path.is_file():
				add_bytes(jar, path.relative_to(CLASSES_DIR).as_posix(), path.read_bytes())

		for name in names:
			if name in redundant:
				continue
			with zipfile.ZipFile(LIB_DIR / name) as lib:
				for info in lib.infolist():
					entry = info.filename
					if info.is_dir() or entry == "META-INF/MANIFEST.MF" or entry.endswith("module-info.class"):
						continue
					if entry.startswith("META-INF/") and entry.rsplit(".", 1)[-1] in ("SF", "DSA", "RSA", "EC"):
						continue
					data = lib.read(entry)
					if entry.startswith("META-INF/services/"):
						merged = services.setdefault(entry, bytearray())
						if data and not data.endswith(b"\n"):
							data += b"\n"
						merged += data
					else:
						add_bytes(jar, entry, data)
		for entry, data in sorted(services.items()):
			add_bytes(jar, entry, bytes(data))

		# Already compressed: stored, so the 50 MB archive is not deflated for nothing.
		jar.write(JDTLS_ZIP, f"resource/{JDTLS_ZIP.name}", compress_type=zipfile.ZIP_STORED)
		for name in matching(names, VENDOR_JUNIT_JARS):
			jar.write(LIB_DIR / name, f"resource/vendor-junit/{name}", compress_type=zipfile.ZIP_STORED)

	os.replace(tmp, JAR_FILE)


def build() -> None:
	BUILD_DIR.mkdir(exist_ok=True)
	compile_main()
	pack_jar()
	print(f"build_clide.py: built {JAR_FILE}", flush=True)


def ensure_jar(force: bool = False) -> str:
	"""clide.jar, built first when missing or older than its inputs."""
	if force or not is_up_to_date():
		build()
	return str(JAR_FILE)


if __name__ == "__main__":
	ensure_jar(force="--force" in sys.argv[1:])
