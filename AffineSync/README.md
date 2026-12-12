# AffineSync

Fusion add-in that logs every saved version of a design into the AFFiNE
workspace, one part page per component in the design's **AFFiNE parts list**,
in the AFFiNE project the design belongs to.

## Projects

A project is any AFFiNE folder whose name starts with `Project:`, for example
`Project: Robotics`. Each design is assigned to one project at the top of the
**AFFiNE parts list** (the choice is stored in the design). Inside the project
folder AffineSync uses:

* a subfolder named **Parts** for the part pages;
* a page whose title contains **Parts Register** (directly in the project
  folder or in Parts) with a database under a **Parts** heading.

If either is missing, the first sync creates it (nothing existing is changed).
Part IDs are counted per project, so `MECH-001` can exist in two projects.
All projects share one part template (`template_doc_id`).

**Template: Project** is the starting point for new projects: pages 1–7
(Overview to Build & Test Log), an empty **8. Parts Register**, and the
**Parts** folder with the shared part template. Its name doesn't start with
`Project:`, so it never appears in Fusion and AffineSync never writes into it.
To start a project, in AFFiNE:

1. create a folder `Project: <name>`;
2. duplicate the template's pages 1–8 (page menu > Duplicate), drag the
   copies into the new folder, and remove the "(1)" AFFiNE adds to the titles;
3. leave the part template where it is. The first sync creates the **Parts**
   folder and fills the register; skip copying page 8 and it creates that too;
4. in Fusion, AFFiNE parts list > **Projects** (refresh).

A design whose project folder was deleted or renamed away from `Project:`
isn't synced: its update stays queued with that error in the Text Commands
panel. Choose another project in the AFFiNE parts list and the queued update moves
to it and goes out with the next sync.

A design must have a project before anything of it is synced. **Sync to
AFFiNE now** in a design without one shows an error and offers to open the
parts list. Saving a design that was set up for AFFiNE but has no project shows
the same error, and the save itself goes through. Designs never set up for
AFFiNE are ignored silently on save.

## What a sync does

Syncing is manual: saving changes nothing in AFFiNE. When you click **Sync to
AFFiNE now** (set `sync_on_save` to true for the old automatic behaviour), for each component in the parts list whose geometry changed since its last
sync, AffineSync:

1. finds its part page in the project's **Parts** folder (by Part ID, then by
   name), or creates one from the template, tags it "Part", sets it to full
   width and adds it to the project's **Parts Register**;
2. adds a row on top of **Revision history**: the next version or revision
   (see below), today's date, and the save comment as "What changed" ("Why"
   and "Result" stay empty for you);
3. isolates the component and takes one picture with several views side by
   side (iso, front, top, right; captioned "Iso | Front | Top | Right"), and
   puts it under a new `### Rev X (date)` heading at the top of **Sketches
   and images**. The views are oriented like the ViewCube. The add-in saves
   each view as a TIFF and joins them into one PNG itself (`affine_sync/stitch.py`,
   standard library only); if that ever fails, the rev gets the iso view alone;
4. updates **Current rev** in the page's Part table, and **Current rev** /
   **Last changed** in the Parts Register.

### Versions and revisions

Each change to a part that already has a page is either:

* a **version**, a small adjustment that needs no new print or order:
  A -> A.1 -> A.2;
* a **revision**, a real change: A.2 -> B (Z -> AA). The version number starts
  again.

A new page always starts at A. The next number comes from the highest one in
the page's Revision history, including rows you typed by hand.

The add-in suggests one per part by comparing it with its last sync. It
suggests a revision when bodies or sub-components were added or removed, or
the volume or the size in any direction changed by more than
`revision_change_pct` (10 %). Anything smaller is a version.

After Sync now finds changed existing parts, the **Confirm changes for AFFiNE**
dialog lists them: part (current rev), what changed (e.g. "volume +1.5%",
"bodies 1 -> 2") and Version A.1 / Revision B. "Set all to" changes every row
at once. **Sync** uploads. **Later** keeps the changes queued; nothing is
uploaded until you confirm, and **Sync to AFFiNE now** asks again. Parts synced
before this feature have no measurement yet, so their first change is
suggested as a version marked "not measured before, please check".

It never edits the Comments section or anything else you typed. It only adds
rows, headings and images, and updates single cells. The affine-mcp server it
starts has the delete and replace tools switched off.

## How it talks to AFFiNE

Each sync starts `node <affine-mcp-server>/dist/index.js` as a subprocess,
speaks MCP JSON-RPC over stdin/stdout, and terminates it afterwards (also on
errors and time-outs). Your login stays in affine-mcp's own saved config
(`%USERPROFILE%\.config\affine-mcp\config`); the add-in never sees or stores
a password.

Tools used: `list_docs_by_tag`, `read_doc`, `instantiate_template_native`,
`add_organize_link`, `add_tag_to_doc`, `update_table_cell`, `read_database_cells`,
`add_database_row`, `update_database_row`, `move_block`, `append_block`,
`update_block`, `upload_blob` (via `AFFINE_BLOB_UPLOAD_FILE_ROOTS` = `data/shots`),
and `delete_block` (only for the template's two placeholder lines on a page
it just created).

The server has no tool for page width, so `affine_sync/page_width.mjs` does it.
It loads the installed server's own config, login and sync code, and sets only
the `pageWidth` field of AffineSync's own new pages (part pages and new Parts
Registers). Pages that already exist keep their width. If the helper fails, the
page stays at standard width and the sync carries on (see `data/sync.log`).

## Install (Windows 11)

1. **Node.js 20.18.1+** (installed: v26). Check with `node --version`.
2. **affine-mcp-server** (installed: 3.12.0):
   ```bash
   npm i -g affine-mcp-server@3.12.0
   ```
3. **Add the add-in to Fusion:** Utilities > Add-Ins (Shift+S) > Add-Ins tab >
   green **+** > select this `AffineSync` folder. Select it and click **Run**;
   tick **Run on Startup**.
4. On first run it copies `config.example.json` to `config.json` and fills in
   `node_exe` and `server_js` with the full paths it finds (Fusion's Python may
   not see your PATH). If it can't find them, it tells you which to set.
5. **Log in:** if you aren't logged in yet, the **Log in to AFFiNE** dialog
   opens by itself (it's also under UTILITIES > ADD-INS). Enter your AFFiNE
   server URL (the field always starts empty), email and password. The add-in
   passes them to `affine-mcp login` on stdin and keeps only the email in
   `config.json`.
   * **Stay signed in** on: affine-mcp stores the email and password in
     `%USERPROFILE%\.config\affine-mcp\config` (plain text, readable by your
     Windows account only through normal profile permissions) and renews the
     session by itself.
   * **Stay signed in** off: only a session cookie is stored there. When it
     expires, syncs queue up and the Text Commands panel says so; log in again
     and the queue is delivered.

   Logging in from a terminal (`affine-mcp login`) works too; then check with
   `affine-mcp status` and `affine-mcp doctor`.

## Use

* **UTILITIES > ADD-INS > AFFiNE parts list** opens a panel like Fusion's
  Bill of Materials (structured): every component of the design, with Qty,
  Type, Part ID and current AFFiNE rev. Click a name to select it in the
  canvas; right-click a row (or its ⋮) for the options below. Part Number and
  Description aren't shown: in a large design Fusion needs about 0.5 s per
  read, which froze the panel for minutes. At the top:
  * **AFFiNE project** of this design (all `Project: ...` folders; click
    **Projects** after adding one in AFFiNE). Nothing syncs until one is chosen.
  * **Skip parts without a body** (on by default, stored in the design):
    assemblies with no body of their own, such as a `SideProfile_Left` that
    only holds sub-components, aren't synced and show in grey italics; their
    sub-components are still listed and synced, and a type set on them is
    inherited by those sub-components. A part
    set to **Hide children** always syncs, so a bought assembly like a hub
    motor still becomes one part. Untick it to sync those assemblies too.
  * **Refresh** and **Sync now**. All controls fit on one row (the panel
    opens 760 wide); the status line at the bottom shows how many parts sync,
    are left out or have no body, and how many **need a type**.

  **Type (required):** every part needs MECH, ELEC or FW before it syncs;
  there is no default. A type set on a component is **inherited** by
  everything below it (shown in grey italics), unless a part below chooses its
  own; so setting MECH on `SideProfile_Left` types all its parts. A part with
  no type of its own or above it is skipped on save (its change waits until
  you choose), and the Text Commands panel lists it. Parts whose name starts
  with a Part ID (`MECH-001 Motor bracket`) or that already have a Part ID in
  AFFiNE show their type fixed.

  **The main assembly** (the top row, the design itself) has no type, no
  options and is never synced as a part, even with a body of its own; the
  parts below it are.

  **Every component syncs unless you leave it out.** The ⋮ menu of a row has
  the same options as the BOM:

  | Option | Effect |
  | --- | --- |
  | Remove from this parent | Leaves this row, and what's below it, out here only. The component still syncs where it's used elsewhere. |
  | Reset to CAD | Undoes "Remove from this parent" on this row. |
  | Hide children (global) | The component syncs as one part; its sub-components don't (e.g. a bought motor assembly). |
  | Remove from all (global) | The component, and what's below it, never syncs. |
  | None (global) | Takes back a global override. |

  The choices are stored in the design (attributes), so they are saved and
  shared with it. Fusion's own BOM choices aren't visible to add-ins, so they
  don't carry over. The first save of a large design creates many pages;
  only `max_shots_per_save` of them get a picture in that save, the others
  get theirs with their next change.
* Designs set up with the older **Track components** dialog keep their choice:
  the list shows it, and the first change in the list converts it (components
  that weren't tracked become "Remove from all", unless a tracked component
  sits below them; those stay in, as the list can't skip a component but keep
  its children).
* **Save** with a version description, then click **Sync to AFFiNE now**.
  Everything changed since the last sync goes out as one version or revision
  per part. If the design has unsaved changes, Sync now warns first.
* **Speed and errors:** a new part takes about 5 s, an update about 6 s. New
  pages come from the add-in's own template **Template: Part (AffineSync)**
  (`addin_template_doc_id`), whose `{{part_id}}`, `{{name}}`, `{{assembly}}`,
  `{{status}}`, `{{rev}}` and `{{date}}` are filled in while copying. Keep its
  layout in step with your part template. Passing AFFiNE errors (no connection
  within 10 s, "too many concurrent writings") are retried after 1, 3 and 8 s;
  "updatedDate could not be confirmed" counts as done (the page is saved). A
  failing part doesn't stop the others; failed parts get a second try after
  5 s, and what's still left waits for the next Sync now.
* **Part Number = Part ID:** after each sync the add-in writes every synced
  part's Part ID (e.g. `MECH-012`) into its Fusion Part Number, a few per
  moment so Fusion stays usable, and says when it's done. Save the design to
  keep them. It remembers what it wrote, so each number is written once (it
  doesn't read Part Numbers back; if you change one by hand, it stays).
  Linked components can't be changed from the assembly; their Part Number is
  left as it is.
* **Sync to AFFiNE now** (also the panel's button) first works out, without
  changing anything, what it would send: changed parts (new pages and
  updates), parts already queued, pictures, and changed parts still without a
  type. It shows that with the expected time and asks OK / Cancel. The
  estimate starts from rough defaults (about 6 s per new page, 4 s per
  update, 3.5 s per picture) and then follows the times measured in your own
  syncs.
* Messages appear in the **Text Commands** panel (File > View > Show Text
  Commands) and in `data/sync.log`.

## Settings (`config.json`)

| Key | Meaning |
| --- | --- |
| `node_exe`, `server_js` | Full paths, filled in automatically |
| `workspace_id`, `template_doc_id` | AFFiNE workspace and the shared part template |
| `part_tag` | Tag given to part pages (`Part`) |
| `id_prefixes`, `default_prefix` | Part ID prefixes |
| `new_part_status` | Status for new parts (`Designed`) |
| `page_width` | Width of new pages: `fullWidth` (default) or `standard` |
| `sync_on_save` | Sync automatically on every save (default false: only Sync now) |
| `addin_template_doc_id` | The add-in's own part template with placeholders (empty: use `template_doc_id` and fill the page with single edits) |
| `skip_autosaves` | Ignore saves that don't create a new version |
| `image_views` | Views in each rev picture, left to right. Any of `iso`, `iso_top_left`, `iso_bottom_right`, `iso_bottom_left`, `front`, `back`, `top`, `bottom`, `left`, `right` (default iso, front, top, right) |
| `view_width`, `view_height`, `view_gap` | Size of each view and the transparent gap between them, in pixels |
| `confirm_changes` | Ask version or revision before uploading changes to existing parts (default true; false uploads the suggestion) |
| `revision_change_pct` | Volume or size change, in %, above which a revision is suggested instead of a version (default 10) |
| `max_shots_per_save` | At most this many pictures per save (each takes about 3 s in which Fusion is busy); default 20 |
| `call_timeout_s`, `sync_timeout_s` | Time-outs per tool call / per sync |

`config.json` and `data/` are git-ignored. Neither ever holds credentials.

## Test without Fusion

```bash
python test_sync.py check
```
```bash
python test_sync.py run "MECH-999 AffineSync test" "Test save comment"
```

`check` is read-only. `run` creates a test part page and register row (delete
them by hand afterwards) and uses its own state in `data/test/`.

## Test plan in Fusion

Use a throw-away design saved to your hub. Watch the Text Commands panel.

1. **Load and log in:** Run the add-in. No setup error appears; the login
   dialog opens. Enter a wrong password: a "Login failed" box explains why,
   Fusion stays responsive. Log in correctly: "Logged in to AFFiNE" with your
   name and your workspace. Three buttons appear under UTILITIES >
   ADD-INS. `config.json` has `node_exe`, `server_js`, URL and email, and no
   password. Stop and run the add-in again: the dialog no longer opens.
2. **Design without a project:** Save a design never set up for AFFiNE.
   Nothing is logged. Task Manager shows no `node.exe` left over. Click **Sync
   to AFFiNE now**: an error says no project is chosen and offers to open the
   parts list; nothing is synced.
3. **Parts list:** In a new design create components `MECH-901 Test bracket`
   (with a sub-component `Test pin`) and `Spacer`, the latter twice. Open
   AFFiNE parts list: it shows the design, `MECH-901 Test bracket` > `Test pin`
   and `Spacer` with Qty 2; the top says to choose a project. Pick `Test`.
   On `Spacer` choose Remove from all: it turns grey and struck through, the
   count drops. The design row has no Type. Set MECH on `MECH-901 Test
   bracket`: `Test pin` shows MECH in grey (inherited); "need a type" goes to 0.
   Close and reopen the panel: the choices are still there.
4. **First save:** Save with the description "First version". Fusion doesn't
   freeze. Within about a minute AFFiNE shows:
   * pages `MECH-901 Test bracket` and `MECH-902 Test pin` in Parts, tagged
     Part, shown at full width; none for `Spacer` or the design itself;
   * Part table filled (ID, Name, Assembly, Current rev A, Status Designed; no Fusion link is written);
   * Revision history row A, today, "First version", Why and Result empty;
   * `Rev A (today)` heading with one picture of that component alone:
     iso, front, top and right side by side, captioned with the view names;
   * two Parts Register rows with rev A, today, linked to the pages.
   * Your Fusion view (isolation, camera) is as it was before saving.
   * **Check the comment:** if "What changed" shows something else than your
     save description (or "Fusion version N"), tell me: the API property for
     the version comment needs adjusting.
5. **Small change (version):** Change a dimension on `MECH-901` by a few
   percent and save with "Thicker wall". The Confirm changes dialog lists only
   `MECH-901 Test bracket (now A)`, the change (e.g. "volume +3.0%") and
   **Version A.1** selected. Click Sync. Only `MECH-901` gets row A.1 above A,
   an image heading `Rev A.1 (date)`, and Current rev A.1 on the page and in
   the register. `MECH-902` is unchanged.
   **Big change (revision):** Add a second body to `MECH-901` (or double its
   length), save. The dialog suggests **Revision B** ("bodies 1 -> 2"). Sync:
   row B is on top, Current rev B.
   **Override and Later:** Make a small change, save, set the row to Revision
   and click **Later**. Nothing is uploaded; the Text Commands panel says it
   waits. Click Sync to AFFiNE now: after the estimate the dialog opens again;
   Sync gives the next letter.
6. **No change:** Save again without changes (if Fusion allows) or click
   **Sync to AFFiNE now**. Nothing new is logged.
7. **Your text is kept:** Type into Why/Result of rev B and add a Comments
   row. Change `MECH-901`, save. Your typed cells and comments are unchanged;
   the new row appears on top.
8. **Rename keeps the page:** Rename `Test pin` to `MECH-902 Test pin v2`,
   change it, save. The rev goes on the existing MECH-902 page (no new page).
9. **Offline:** Disconnect the network (or stop AFFiNE). Change and save.
   The panel says the update is queued; `data/queue.json` holds it; no
   `node.exe` remains. Reconnect, save again (or Sync now): both revs arrive,
   the queue is empty.
10. **Leave out:** In the parts list choose Remove from this parent on
    `MECH-902 Test pin`. Change it and save: nothing is logged for it. Choose
    Hide children on `MECH-901` instead: same result. Reset it: the next
    change is logged again.
11. **Stop:** Stop the add-in during a sync. No `node.exe` remains.
12. **Second project:** In AFFiNE create an empty folder `Project: Test`. In
    Fusion, AFFiNE parts list > **Projects**: it appears. Use it in a
    second design with a component `MECH-001 Other part`, save. AFFiNE gets a
    **Parts** folder and a **Parts Register** page inside `Project: Test`, the
    part page lands there, and the first project's register is untouched.
13. **Clean up:** Delete the test pages and register rows in AFFiNE by hand.
