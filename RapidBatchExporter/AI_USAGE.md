# Rapid Batch Exporter - use by an AI assistant or script

This file is written for an AI assistant (or anyone scripting Fusion) that
should export bodies with the **Bodies Exporter** of this add-in.

## How it works

- Export settings belong to the **design**: export groups (what to export, as
  which format, separate or combined) and options (body types, visibility,
  naming, DXF options). They are saved inside the design.
- The user sets them in the Bodies Exporter dialog (**Utilities > Bodies
  Exporter**). They are saved when the dialog closes, by OK or Close.
- You read and change the same settings through the API below. Changes you
  save show up in the dialog next time, and the user's changes show up for
  you. Whoever changed them last wins.
- **Use the saved settings.** Read them with `get_settings()` before
  exporting. Only change them when the user asks you to.

## Calling the API

The add-in must be running (Utilities > Scripts and Add-ins). Run a Python
script inside Fusion, for example through the Fusion MCP `script` tool, with
the design to export open and active:

```python
import adsk.core
import rapid_batch_exporter_api as rbe

def run(_context: str):
    print(rbe.get_settings())
    print(rbe.export(r"D:\Exports\Beetle"))
```

If `import rapid_batch_exporter_api` fails, the add-in isn't running: ask the
user to start RapidBatchExporter.

No dialogs are shown. Errors in what you pass raise `ValueError` or
`RuntimeError` with a message that says what to fix.

## get_settings()

Returns the active design's saved settings:

```python
{
  "api_version": 1,
  "design": "V2 Beetle Assembly v12",
  "folder": "D:\\Exports\\Beetle",        # last export folder ("" if none)
  "groups": [
    {"name": "Prints", "enabled": True, "mode": "Separate", "format": "3MF",
     "subfolder": False,
     "items": [{"occurrence": "V2 Leg Assembly (9.5mm):2"},
               {"occurrence": "Wheel:1", "body": "Tyre"},
               {"root": True}],
     "missing": 0}                         # saved items no longer in the design
  ],
  "options": {"solid": True, "visible_only": True, ...},
  "valid": {"modes": [...], "formats": {...}, "options": [...]}
}
```

## export(folder=None, groups=None, overwrite=True)

Exports with the saved settings.

- `folder`: output folder, created if needed. Default: the last export folder
  of this design.
- `groups`: list of group names to export. Default: every group whose
  **Export** box is ticked. Named groups are exported even when unticked.
- `overwrite`: existing files are replaced (default). With `False` they are
  kept and listed as skipped.

Returns:

```python
{"ok": True, "folder": "D:\\Exports\\Beetle",
 "exported": {"Prints": ["leg_core_9.5mm.3mf", ...]},   # relative to folder
 "skipped": [...], "errors": [...], "cancelled": False}
```

Report `skipped` and `errors` to the user. STEP, IGES and SAT exports open a
temporary document tab for a moment and close it again; that is expected.

## set_settings(changes)

Changes the saved settings and returns the new `get_settings()`. Everything is
checked first; on an error nothing is saved.

```python
rbe.set_settings({
    "options": {"visible_only": False, "prefix": "rev2"},   # only these change
    "groups": [                                             # the complete new list
        {"name": "Prints", "format": "STL"},                # existing: other fields kept
        {"name": "Assembly", "mode": "Combined", "format": "STEP",
         "items": [{"root": True}]},                        # new: needs items
    ],
    "folder": r"D:\Exports\Beetle",
})
```

- **options**: only the options you give change. Names and meaning:

  | Option | Meaning | Default |
  |---|---|---|
  | `include_subcomponents` | include bodies of sub-components of selected components | false |
  | `solid`, `surface`, `sheet_metal` | body types to include | true, false, false |
  | `visible_only` | skip hidden bodies | true |
  | `instances_once` | Separate: one file per distinct body, not per instance | false |
  | `component_name` | component name in file names | false |
  | `configuration_name` | configuration name in file names (Separate) | true |
  | `name_step_bodies` | name every body inside STEP files (slicer friendly) | true |
  | `document_name_prefix` | document name as file name prefix | false |
  | `milestone_suffix` | milestone `V#` as file name suffix | false |
  | `prefix`, `suffix` | fixed text before/after file names | "" |
  | `dxf_bend_lines`, `dxf_extent_lines`, `dxf_splines_to_polylines` | DXF flat pattern options | false |

- **groups**: the full list, in order; groups you leave out are removed. An
  entry with the name of an existing group may give only the fields to change.
  Fields: `name`, `enabled` (the Export box), `mode` (`Separate` or
  `Combined`), `format` (Separate: 3MF, STEP, STL, OBJ, IGES, SAT, DXF;
  Combined: STEP, IGES, SAT), `subfolder` (Separate only), `items`.
- **items**: `{"occurrence": "Assembly:1+Part:1"}` for a component instance
  (full path as `Occurrence.fullPathName`, or just the path string),
  `{"occurrence": "Part:1", "body": "Body1"}` for one body of it,
  `{"body": "Body1"}` for a body of the top-level component, or
  `{"root": True}` for the whole design.
- **folder**: the default export folder.

To change one group without touching the others, read `get_settings()`, edit
its `groups` list and pass it back.
