import tarfile
from pathlib import Path

from csorchestrator.portable.package_version import PackageVersion
from csorchestrator.portable.release_manifest import (
    ManifestVersionsEntry,
    ReleaseManifest,
    create_archive_filename,
    load_release_manifest_single_variant_and_prepare_archive,
)

VARIANT = "csv1-linux-ubuntu24.04-x64-generic-gcc-default-ninja"


def _install_tree(base: Path) -> Path:
    """An installed library (base/<variant>/mylib) with files at several depths, and its single-variant manifest."""
    lib = base / VARIANT / "mylib"
    (lib / "include" / "mylib" / "detail").mkdir(parents=True)
    (lib / "include" / "mylib" / "mylib.hpp").write_bytes(b"// mylib\n")
    (lib / "include" / "mylib" / "detail" / "impl.hpp").write_bytes(b"// impl\n")
    (lib / "lib" / "cmake" / "mylib").mkdir(parents=True)
    (lib / "lib" / "cmake" / "mylib" / "mylibConfig.cmake").write_bytes(b"# config\n")
    (lib / "lib" / "libmylib.a").write_bytes(b"\0" * 64)
    # a shared library and its links, as installed on Linux (libmylib.so -> libmylib.so.2 -> libmylib.so.2.0.0)
    (lib / "lib" / "libmylib.so.2.0.0").write_bytes(b"\1" * 64)
    (lib / "lib" / "libmylib.so.2").symlink_to("libmylib.so.2.0.0")
    (lib / "lib" / "libmylib.so").symlink_to("libmylib.so.2")

    manifest = ReleaseManifest(
        project_name="proj",
        project_version="1.0.0",
        additional_files=[],
        packages={"mylib"},
        headers_only_packages=set(),
        dependencies={},
        dependencies_dev={},
        output_bundle_file_name=None,
        variants=[ManifestVersionsEntry(variant=VARIANT, entries=[PackageVersion(name="mylib", version="2.0.0")])],
    )
    manifest_path = base / "single.csOrchestratorManifest"
    manifest.write_release_manifest(manifest_path)
    return manifest_path


def test_archive_has_each_path_once(tmp_path: Path) -> None:
    manifest_path = _install_tree(tmp_path)

    errors = load_release_manifest_single_variant_and_prepare_archive(manifest_path, "proj-1.0.0", VARIANT, tmp_path)
    assert errors == []

    archive = tmp_path / create_archive_filename("proj-1.0.0", VARIANT, "mylib", "2.0.0")
    with tarfile.open(archive) as tar:
        names = tar.getnames()

    assert len(names) == len(set(names))
    assert set(names) == {
        "mylib",
        "mylib/include",
        "mylib/include/mylib",
        "mylib/include/mylib/detail",
        "mylib/include/mylib/detail/impl.hpp",
        "mylib/include/mylib/mylib.hpp",
        "mylib/lib",
        "mylib/lib/cmake",
        "mylib/lib/cmake/mylib",
        "mylib/lib/cmake/mylib/mylibConfig.cmake",
        "mylib/lib/libmylib.a",
        "mylib/lib/libmylib.so",
        "mylib/lib/libmylib.so.2",
        "mylib/lib/libmylib.so.2.0.0",
    }


def test_archive_has_the_installed_files(tmp_path: Path) -> None:
    manifest_path = _install_tree(tmp_path)
    assert (
        load_release_manifest_single_variant_and_prepare_archive(manifest_path, "proj-1.0.0", VARIANT, tmp_path) == []
    )

    with tarfile.open(tmp_path / create_archive_filename("proj-1.0.0", VARIANT, "mylib", "2.0.0")) as tar:
        impl = tar.extractfile("mylib/include/mylib/detail/impl.hpp")
        lib = tar.extractfile("mylib/lib/libmylib.a")
        assert impl is not None and lib is not None
        assert impl.read() == b"// impl\n"
        assert lib.read() == b"\0" * 64
        assert tar.getmember("mylib/include/mylib/detail").isdir()


def test_archive_keeps_the_symlinks(tmp_path: Path) -> None:
    manifest_path = _install_tree(tmp_path)
    assert (
        load_release_manifest_single_variant_and_prepare_archive(manifest_path, "proj-1.0.0", VARIANT, tmp_path) == []
    )

    with tarfile.open(tmp_path / create_archive_filename("proj-1.0.0", VARIANT, "mylib", "2.0.0")) as tar:
        so = tar.getmember("mylib/lib/libmylib.so")
        so_2 = tar.getmember("mylib/lib/libmylib.so.2")
        assert so.issym() and so.linkname == "libmylib.so.2"
        assert so_2.issym() and so_2.linkname == "libmylib.so.2.0.0"
        assert tar.getmember("mylib/lib/libmylib.so.2.0.0").isfile()
