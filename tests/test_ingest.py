from __future__ import annotations

from pathlib import Path

from nbo.core.ingest import leads_from_text, link_list, plan_add, queue_leads
from nbo.core.models import Platform
from nbo.core.paths import Paths
from nbo.storage.db import Store


def test_link_list_splits_only_pure_lists() -> None:
    assert link_list("1. https://a.com/x\n2. https://b.com/y") == [
        "https://a.com/x", "https://b.com/y"]
    assert link_list("IG: https://a.com/x TikTok: https://b.com/y") is not None
    assert link_list("Amapiano night at the Alchemist https://a.com/x https://b.com/y") is None
    assert link_list("https://a.com/x") is None


def test_leads_from_text_one_per_listed_link() -> None:
    leads = leads_from_text("https://instagram.com/reel/A1/?igsh=1\nhttps://example.com/e",
                            source="telegram", platform=Platform.TELEGRAM)
    assert [lead.urls for lead in leads] == [["https://instagram.com/p/A1"],
                                             ["https://example.com/e"]]
    assert leads[0].platform is Platform.INSTAGRAM
    assert leads[1].platform is Platform.WEB


def test_leads_from_text_keeps_description_with_links() -> None:
    [lead] = leads_from_text("Jazz night, Saturday 8pm https://example.com/jazz",
                             source="telegram", platform=Platform.TELEGRAM)
    assert lead.urls == ["https://example.com/jazz"] and "Jazz night" in lead.text


def test_same_link_shared_differently_is_a_duplicate(store: Store) -> None:
    first = leads_from_text("https://www.instagram.com/reel/A1/?igsh=abc", source="t",
                            platform=Platform.TELEGRAM)
    again = leads_from_text("look! https://instagram.com/p/A1", source="t",
                            platform=Platform.TELEGRAM)
    assert len(queue_leads(store, first).added) == 1
    result = queue_leads(store, again)
    assert not result.added and len(result.duplicates) == 1


def test_dry_run_queues_nothing(store: Store) -> None:
    leads = leads_from_text("https://example.com/a", source="t", platform=Platform.WEB)
    assert len(queue_leads(store, leads, dry_run=True).added) == 1
    assert store.recent_leads() == []


def test_plan_add_links_files_and_text(paths: Paths, tmp_path: Path) -> None:
    poster = tmp_path / "in" / "poster.JPG"
    poster.parent.mkdir()
    poster.write_bytes(b"fake image")
    links = tmp_path / "in" / "links.txt"
    links.write_text("- https://a.com/1 (Friday)\n- https://b.com/2\n", encoding="utf-8")
    plan = plan_add(["https://a.com/x?utm_source=x", str(poster), str(links), "nope.png"],
                    paths.media_dir, note="from the team")
    urls = [lead.urls for lead in plan.leads if lead.urls]
    assert ["https://a.com/x"] in urls and ["https://a.com/1"] in urls
    file_leads = [lead for lead in plan.leads if lead.file_paths]
    assert len(file_leads) == 1
    stored = Path(file_leads[0].file_paths[0])
    assert stored.is_file() and stored.parent.parent.name == "manual" and stored.suffix == ".jpg"
    assert file_leads[0].text == "from the team"
    assert len(plan.problems) == 1 and "nope.png" in plan.problems[0]


def test_plan_add_together_and_folders(paths: Paths, tmp_path: Path) -> None:
    folder = tmp_path / "posters"
    folder.mkdir()
    (folder / "a.png").write_bytes(b"a")
    (folder / "b.png").write_bytes(b"b")
    (folder / "notes.docx").write_bytes(b"x")  # ignored: not a supported type
    plan = plan_add([str(folder), "example.com/event"], paths.media_dir, together=True)
    assert len(plan.leads) == 1
    lead = plan.leads[0]
    assert len(lead.file_paths) == 2 and lead.urls == ["https://example.com/event"]


def test_same_poster_twice_is_a_duplicate(paths: Paths, store: Store, tmp_path: Path) -> None:
    one, two = tmp_path / "one.png", tmp_path / "two.png"
    one.write_bytes(b"same poster")
    two.write_bytes(b"same poster")
    first = plan_add([str(one)], paths.media_dir)
    second = plan_add([str(two)], paths.media_dir)
    assert len(queue_leads(store, first.leads).added) == 1
    assert len(queue_leads(store, second.leads).duplicates) == 1


def test_text_file_description_is_one_lead(paths: Paths, tmp_path: Path) -> None:
    text = tmp_path / "event.txt"
    text.write_text("Sauti Sol tribute night\nSaturday 7pm at the KNT\nTickets 1500",
                    encoding="utf-8")
    plan = plan_add([str(text)], paths.media_dir)
    assert len(plan.leads) == 1 and "KNT" in plan.leads[0].text


def test_note_only(paths: Paths) -> None:
    plan = plan_add([], paths.media_dir, note="Open mic every Wednesday at Kofi House")
    assert len(plan.leads) == 1
