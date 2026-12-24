from pdfua import scan


def test_every_version_of_an_original_is_kept(tmp_path):
    root, backup = tmp_path / "docs", tmp_path / "backup"
    root.mkdir()
    new = tmp_path / "tagged.pdf"

    def swap(original, tagged, ours=None):
        if original:
            (root / "a.pdf").write_bytes(original)
        new.write_bytes(tagged)
        scan.backup_and_swap(root, backup, "a.pdf", new, ours)

    swap(b"%PDF- one", b"%PDF- one, tagged")
    ours = scan._sha256(root / "a.pdf")
    swap(None, b"%PDF- one, tagged again", ours)  # tagging our own file again: the original stays the backup
    assert (backup / "a.pdf").read_bytes() == b"%PDF- one"
    swap(b"%PDF- two", b"%PDF- two, tagged", ours)
    assert (backup / "a.pdf").read_bytes() == b"%PDF- two"
    assert sorted(p.read_bytes() for p in backup.iterdir()) == [b"%PDF- one", b"%PDF- two"]
