"""Configuration and catalogue mapping for Wahapedia 11e -> BSData JSON."""

from __future__ import annotations

from dataclasses import dataclass, field

WAHAPEDIA_BASE_URL = "https://wahapedia.ru/wh40k11ed"

WAHAPEDIA_CSV_FILES: tuple[str, ...] = (
    "Last_update.csv",
    "Factions.csv",
    "Source.csv",
    "Datasheets.csv",
    "Datasheets_abilities.csv",
    "Datasheets_keywords.csv",
    "Datasheets_models.csv",
    "Datasheets_options.csv",
    "Datasheets_wargear.csv",
    "Datasheets_unit_composition.csv",
    "Datasheets_models_cost.csv",
    "Datasheets_stratagems.csv",
    "Datasheets_enhancements.csv",
    "Datasheets_detachment_abilities.csv",
    "Datasheets_leader.csv",
    "Stratagems.csv",
    "Abilities.csv",
    "Enhancements.csv",
    "Enhancements_wargear.csv",
    "Detachment_abilities.csv",
    "Detachments.csv",
    "Detachments_chapter_dp.csv",
)

STATE_FILENAME = ".wahapedia-state.json"
GAME_SYSTEM_FILENAME = "Warhammer 40,000.json"

# Space Marine chapter faction keywords present in Wahapedia Datasheets_keywords.csv
SM_CHAPTER_KEYWORDS: tuple[str, ...] = (
    "Black Templars",
    "Blood Angels",
    "Dark Angels",
    "Deathwatch",
    "Imperial Fists",
    "Iron Hands",
    "Raven Guard",
    "Salamanders",
    "Space Wolves",
    "Ultramarines",
    "White Scars",
)

# Explicit detachment name -> SM chapter overrides for detachments whose text
# mentions multiple chapters or uses chapter-specific lore names.
SM_DETACHMENT_CHAPTER_MAP: dict[str, str] = {
    "Black Spear Task Force": "Deathwatch",
    "Deathwatch Support": "Deathwatch",
    "Inner Circle Task Force": "Dark Angels",
    "Wrath of the Rock": "Dark Angels",
    "Darkflight Pursuit": "Dark Angels",
    "Angelic Inheritors": "Blood Angels",
    "Encarmine Speartip": "Blood Angels",
    "Wrath of the Doomed": "Blood Angels",
    "Champions of Fenris": "Space Wolves",
    "Saga of the Beastslayer": "Space Wolves",
    "Saga of the Great Wolf": "Space Wolves",
    "Forgefather's Seekers": "Salamanders",
    "Shadowmark Talon": "Raven Guard",
    "Spearpoint Task Force": "White Scars",
    "Blade of Ultramar": "Ultramarines",
    "Ceramite Sentinels": "Imperial Fists",
    "Marshal's Household": "Black Templars",
    "Vow-sworn Crusaders": "Black Templars",
    "Fist of the God-Emperor": "Black Templars",
    "Medusa's Wrath": "Iron Hands",
}


@dataclass(frozen=True)
class DetachmentUnitGate:
    """Units carrying `faction_keyword` in `faction_id` require `detachment_name`."""

    faction_id: str
    faction_keyword: str
    detachment_name: str
    exclude_faction_keyword: str | None = None
    cannot_be_warlord: bool = True
    # Optional combined points cap by Battle Size (Incursion, Strike Force, Onslaught)
    pts_caps: tuple[int, int, int] | None = None


DETACHMENT_UNIT_GATES: tuple[DetachmentUnitGate, ...] = (
    DetachmentUnitGate(
        faction_id="DG",
        faction_keyword="Plague Legions",
        detachment_name="Tallyband Summoners",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="EC",
        faction_keyword="Legions of Excess",
        detachment_name="Carnival of Excess",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="TS",
        faction_keyword="Scintillating Legions",
        detachment_name="Changehost of Deceit",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="WE",
        faction_keyword="Blood Legions",
        detachment_name="Khorne Daemonkin",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="CD",
        faction_keyword="Heretic Astartes",
        detachment_name="Shadow Legion",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="GC",
        faction_keyword="Astra Militarum",
        detachment_name="Brood Brother Auxilia",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="GC",
        faction_keyword="Tyranids",
        detachment_name="Final Day",
        pts_caps=(500, 1000, 1500),
    ),
    DetachmentUnitGate(
        faction_id="QI",
        faction_keyword="Adeptus Mechanicus",
        detachment_name="Questor Forgepact",
        pts_caps=(500, 500, 500),
    ),
    DetachmentUnitGate(
        faction_id="QT",
        faction_keyword="Heretic Astartes",
        detachment_name="Iconoclast Fiefdom",
        pts_caps=(500, 500, 500),
    ),
    DetachmentUnitGate(
        faction_id="AE",
        faction_keyword="Ynnari",
        exclude_faction_keyword="Asuryani",
        detachment_name="Devoted of Ynnead",
        cannot_be_warlord=False,
        pts_caps=None,
    ),
)


@dataclass(frozen=True)
class CatalogueLinkSpec:
    name: str
    target_id: str
    import_root_entries: bool = True


@dataclass(frozen=True)
class CatalogueSpec:
    filename: str
    name: str
    catalogue_id: str
    faction_ids: tuple[str, ...]
    library: bool = False
    sm_chapter: str | None = None
    is_sm_base: bool = False
    catalogue_links: tuple[CatalogueLinkSpec, ...] = field(default_factory=tuple)
    # Optional override for Faction: <X> category when Wahapedia uses a different label
    default_faction_keyword: str | None = None


# Preserve exact existing BSData catalogue IDs and filenames in this repository.
SPACE_MARINES_ID = "e0af-67df-9d63-8fb7"
UNALIGNED_FORCES_ID = "581a-46b9-5b86-44b7"

UNALIGNED_LINK = CatalogueLinkSpec(
    name="Unaligned Forces",
    target_id=UNALIGNED_FORCES_ID,
    import_root_entries=True,
)
SM_PARENT_LINK = CatalogueLinkSpec(
    name="Imperium - Space Marines",
    target_id=SPACE_MARINES_ID,
    import_root_entries=True,
)

CATALOGUE_SPECS: tuple[CatalogueSpec, ...] = (
    # --- Playable Faction Catalogues ---
    CatalogueSpec(
        filename="Aeldari - Craftworlds.json",
        name="Xenos - Aeldari",
        catalogue_id="34a5-8c7e-f468-82d1",
        faction_ids=("AE",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Asuryani",
    ),
    CatalogueSpec(
        filename="Aeldari - Drukhari.json",
        name="Xenos - Drukhari",
        catalogue_id="38de-521f-1ce0-44a0",
        faction_ids=("DRU",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Drukhari",
    ),
    CatalogueSpec(
        filename="Chaos - Chaos Daemons.json",
        name="Chaos - Chaos Daemons",
        catalogue_id="d265-877b-e03d-30ca",
        faction_ids=("CD",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Legiones Daemonica",
    ),
    CatalogueSpec(
        filename="Chaos - Chaos Knights.json",
        name="Chaos - Chaos Knights",
        catalogue_id="46d8-abc8-ef3a-9f85",
        faction_ids=("QT",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Chaos Knights",
    ),
    CatalogueSpec(
        filename="Chaos - Chaos Space Marines.json",
        name="Chaos - Chaos Space Marines",
        catalogue_id="c8da-e875-58f7-f6d6",
        faction_ids=("CSM",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Heretic Astartes",
    ),
    CatalogueSpec(
        filename="Chaos - Death Guard.json",
        name="Chaos - Death Guard",
        catalogue_id="5108-f98-63c2-53cb",
        faction_ids=("DG",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Death Guard",
    ),
    CatalogueSpec(
        filename="Chaos - Emperor's Children.json",
        name="Chaos - Emperor's Children",
        catalogue_id="03fe-a162-4c02-f07b",
        faction_ids=("EC",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Emperor's Children",
    ),
    CatalogueSpec(
        filename="Chaos - Thousand Sons.json",
        name="Chaos - Thousand Sons",
        catalogue_id="1069-10ff-3ba9-873b",
        faction_ids=("TS",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Thousand Sons",
    ),
    CatalogueSpec(
        filename="Chaos - Titanicus Traitoris.json",
        name="Chaos - Titanicus Traitoris",
        catalogue_id="880c-c7e-4a43-a0c1",
        faction_ids=("TL",),
        catalogue_links=(UNALIGNED_LINK,),
    ),
    CatalogueSpec(
        filename="Chaos - World Eaters.json",
        name="Chaos - World Eaters",
        catalogue_id="df9a-59b2-f464-59ad",
        faction_ids=("WE",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="World Eaters",
    ),
    CatalogueSpec(
        filename="Genestealer Cults.json",
        name="Xenos - Genestealer Cults",
        catalogue_id="3bdf-a114-5035-c6ac",
        faction_ids=("GC",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Genestealer Cults",
    ),
    CatalogueSpec(
        filename="Imperium - Adepta Sororitas.json",
        name="Imperium - Adepta Sororitas",
        catalogue_id="b39e-4401-8f3e-fdf7",
        faction_ids=("AS",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Adepta Sororitas",
    ),
    CatalogueSpec(
        filename="Imperium - Adeptus Custodes.json",
        name="Imperium - Adeptus Custodes",
        catalogue_id="1f19-6509-d906-ca10",
        faction_ids=("AC",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Adeptus Custodes",
    ),
    CatalogueSpec(
        filename="Imperium - Adeptus Mechanicus.json",
        name="Imperium - Adeptus Mechanicus",
        catalogue_id="77b9-2f66-3f9b-5cf3",
        faction_ids=("AdM",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Adeptus Mechanicus",
    ),
    CatalogueSpec(
        filename="Imperium - Adeptus Titanicus.json",
        name="Imperium - Adeptus Titanicus",
        catalogue_id="bdc0-c0d-72d7-87e2",
        faction_ids=("TL",),
        catalogue_links=(UNALIGNED_LINK,),
    ),
    CatalogueSpec(
        filename="Imperium - Agents of the Imperium.json",
        name="Imperium - Agents of the Imperium",
        catalogue_id="b00-cd86-4b4c-97ba",
        faction_ids=("AoI",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Agents of the Imperium",
    ),
    CatalogueSpec(
        filename="Imperium - Astra Militarum.json",
        name="Imperium - Astra Militarum",
        catalogue_id="b0ae-12a5-c84-ea45",
        faction_ids=("AM",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Astra Militarum",
    ),
    CatalogueSpec(
        filename="Imperium - Grey Knights.json",
        name="Imperium - Grey Knights",
        catalogue_id="50c4-3e83-fe54-97c4",
        faction_ids=("GK",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Grey Knights",
    ),
    CatalogueSpec(
        filename="Imperium - Imperial Knights.json",
        name="Imperium - Imperial Knights",
        catalogue_id="25dd-7aa0-6bf4-f2d5",
        faction_ids=("QI",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Imperial Knights",
    ),
    CatalogueSpec(
        filename="Imperium - Space Marines.json",
        name="Imperium - Adeptus Astartes - Space Marines",
        catalogue_id=SPACE_MARINES_ID,
        faction_ids=("SM",),
        is_sm_base=True,
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Adeptus Astartes",
    ),
    # --- Space Marines Chapter Catalogues (link to Imperium - Space Marines) ---
    CatalogueSpec(
        filename="Imperium - Black Templars.json",
        name="Imperium - Adeptus Astartes - Black Templars",
        catalogue_id="36d3-36bc-68dd-40ac",
        faction_ids=("SM",),
        sm_chapter="Black Templars",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Black Templars",
    ),
    CatalogueSpec(
        filename="Imperium - Blood Angels.json",
        name="Imperium - Adeptus Astartes - Blood Angels",
        catalogue_id="4ef9-15ce-e3e6-36de",
        faction_ids=("SM",),
        sm_chapter="Blood Angels",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Blood Angels",
    ),
    CatalogueSpec(
        filename="Imperium - Dark Angels.json",
        name="Imperium - Adeptus Astartes - Dark Angels",
        catalogue_id="470a-6daa-9014-12df",
        faction_ids=("SM",),
        sm_chapter="Dark Angels",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Dark Angels",
    ),
    CatalogueSpec(
        filename="Imperium - Deathwatch.json",
        name="Imperium - Adeptus Astartes - Deathwatch",
        catalogue_id="f89b-84e0-6e3b-f1e2",
        faction_ids=("SM",),
        sm_chapter="Deathwatch",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Deathwatch",
    ),
    CatalogueSpec(
        filename="Imperium - Imperial Fists.json",
        name="Imperium - Adeptus Astartes - Imperial Fists",
        catalogue_id="5d6e-fd3-330a-11dd",
        faction_ids=("SM",),
        sm_chapter="Imperial Fists",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Imperial Fists",
    ),
    CatalogueSpec(
        filename="Imperium - Iron Hands.json",
        name="Imperium - Adeptus Astartes - Iron Hands",
        catalogue_id="f27e-18c0-b73e-748e",
        faction_ids=("SM",),
        sm_chapter="Iron Hands",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Iron Hands",
    ),
    CatalogueSpec(
        filename="Imperium - Raven Guard.json",
        name="Imperium - Adeptus Astartes - Raven Guard",
        catalogue_id="6e59-e1ee-47ad-6ce5",
        faction_ids=("SM",),
        sm_chapter="Raven Guard",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Raven Guard",
    ),
    CatalogueSpec(
        filename="Imperium - Salamanders.json",
        name="Imperium - Adeptus Astartes - Salamanders",
        catalogue_id="2261-79a5-19d9-1668",
        faction_ids=("SM",),
        sm_chapter="Salamanders",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Salamanders",
    ),
    CatalogueSpec(
        filename="Imperium - Space Wolves.json",
        name="Imperium - Adeptus Astartes - Space Wolves",
        catalogue_id="94bb-3284-ee14-57a1",
        faction_ids=("SM",),
        sm_chapter="Space Wolves",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Space Wolves",
    ),
    CatalogueSpec(
        filename="Imperium - Ultramarines.json",
        name="Imperium - Adeptus Astartes - Ultramarines",
        catalogue_id="4029-9237-e8db-af55",
        faction_ids=("SM",),
        sm_chapter="Ultramarines",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="Ultramarines",
    ),
    CatalogueSpec(
        filename="Imperium - White Scars.json",
        name="Imperium - Adeptus Astartes - White Scars",
        catalogue_id="67c1-fc13-f9a1-cbbf",
        faction_ids=("SM",),
        sm_chapter="White Scars",
        catalogue_links=(SM_PARENT_LINK,),
        default_faction_keyword="White Scars",
    ),
    # --- Remaining Xenos Playable Catalogues ---
    CatalogueSpec(
        filename="Leagues of Votann.json",
        name="Xenos - Leagues of Votann",
        catalogue_id="f616-3f08-ee8e-3349",
        faction_ids=("LoV",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Leagues of Votann",
    ),
    CatalogueSpec(
        filename="Necrons.json",
        name="Xenos - Necrons",
        catalogue_id="b654-a18a-ea1-3bf2",
        faction_ids=("NEC",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Necrons",
    ),
    CatalogueSpec(
        filename="Orks.json",
        name="Xenos - Orks",
        catalogue_id="a55f-b7b3-6c65-a05f",
        faction_ids=("ORK",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Orks",
    ),
    CatalogueSpec(
        filename="T'au Empire.json",
        name="Xenos - T'au Empire",
        catalogue_id="d81a-61dd-6d27-a3ce",
        faction_ids=("TAU",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="T'au Empire",
    ),
    CatalogueSpec(
        filename="Tyranids.json",
        name="Xenos - Tyranids",
        catalogue_id="b984-7317-81cc-20f",
        faction_ids=("TYR",),
        catalogue_links=(UNALIGNED_LINK,),
        default_faction_keyword="Tyranids",
    ),
    # --- Shared Library Catalogues (kept up-to-date for ally/reference imports) ---
    CatalogueSpec(
        filename="Aeldari - Aeldari Library.json",
        name="Aeldari - Aeldari Library",
        catalogue_id="dfcf-1214-b57-2205",
        faction_ids=("AE", "DRU"),
        library=True,
    ),
    CatalogueSpec(
        filename="Chaos - Chaos Daemons Library.json",
        name="Chaos - Daemons Library",
        catalogue_id="b45c-af22-788a-dfd6",
        faction_ids=("CD",),
        library=True,
    ),
    CatalogueSpec(
        filename="Chaos - Chaos Knights Library.json",
        name="Chaos - Chaos Knights Library",
        catalogue_id="8106-aad2-918a-9ac",
        faction_ids=("QT",),
        library=True,
    ),
    CatalogueSpec(
        filename="Imperium - Astra Militarum - Library.json",
        name="Imperium - Astra Militarum - Library",
        catalogue_id="5a44-f048-114b-e3ff",
        faction_ids=("AM",),
        library=True,
    ),
    CatalogueSpec(
        filename="Imperium - Imperial Knights - Library.json",
        name="Imperium - Imperial Knights - Library",
        catalogue_id="1b6d-dc06-5db9-c7d1",
        faction_ids=("QI",),
        library=True,
    ),
    CatalogueSpec(
        filename="Library - Titans.json",
        name="Library - Titans",
        catalogue_id="7481-280e-b55e-7867",
        faction_ids=("TL",),
        library=True,
    ),
    CatalogueSpec(
        filename="Library - Tyranids.json",
        name="Library - Tyranids",
        catalogue_id="374d-45f0-5832-001e",
        faction_ids=("TYR",),
        library=True,
    ),
)


def specs_by_filename() -> dict[str, CatalogueSpec]:
    return {s.filename: s for s in CATALOGUE_SPECS}
