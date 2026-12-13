# Reading PocketDock results

[Back to PocketDock](../README.md) · [한국어](Reference-KO.md#화면과-결과-확인)

## Check the pocket first

Choose the human target and check its UniProt ID. **포켓 후보** counts catalog entries. **사전 통과** counts those that pass the first check. Select **포켓 목록 보기** to search all entries, inspect a structure, or export the full filtered list to CSV.

For DSG1 (Q02413), the current catalog has 14 candidates. Nine fail the predicted pocket score check and five more fail the mean pLDDT check. Zero pass, so no automatic docking runs. This gives no evidence about caffeine binding. Workbench lets you inspect an individual mapped pocket with **이 포켓 직접 선택**. Manual results skip the automatic quality checks. Library runs always use standard checks.

## Reading the Excel file

The first tab, **지표 설명** (Field guide), explains each field and how to read its values. Search for a field, then click the sheet name in the last column to jump to it. A blank means the value is unavailable or does not apply. When importing data, select the results sheet by name.

## One compound

Open **연구노트** (Research notes). Under **실행 기록** (Run history), **전체** (All) shows both Workbench and Library runs. Choose **워크벤치** (Workbench) to see single-compound runs and select **결과 보기** (View results). A **pose** is the predicted position and orientation of the compound in a protein pocket. Check the protein and pocket IDs before comparing poses.

If you already know the four-character PDB ID, search for it in Workbench or choose **직접 검색** (Direct search) in Library. Select the matching human protein and confirm the pocket number. Search covers the local HOTPocket catalog.

Expand **구조와 포켓** (Structure and pocket) to check the selected residues and any missing coordinates. In Workbench results, **탐색 범위 보기** (Show search box) draws the saved search region around the protein when available.

## A panel of compounds

To save the compound list before a run, open **라이브러리 → 화합물 목록** (Library → Compound list). Click a column heading to sort all matches, then click **엑셀 저장** (Save to Excel). The workbook includes every matching page in the displayed order. Sorting and searching leave the docking panel unchanged.

1. Open **연구노트 → 라이브러리** (Research notes → Library) and select **결과 보기**. Each panel counts as one run, regardless of its size. If earlier library records are available, use **이전 기록만** to show just those records.
2. Choose **Excel + 3D 보고서 ZIP** and extract the files. Open the HTML report in Edge or Chrome to explore the 3D poses offline. Open the Excel file to review the full table and run settings.
3. If the table includes several pockets, select one under **대표 구조와 포켓** to sort by score. Click a compound to see its pose.

In the Workbench, select a row under **후보별 결과** (Candidate results). Check the pocket ID above the viewer against the same ID in the Excel sheet. The selected score, pose, and contacts refer to that candidate. Missing contacts in older runs stay unreported. Drag the divider, or focus it and use the arrow keys. Press Enter to reset the layout. On narrow screens, look below the table for the viewer.

New runs record the pocket policy and its version. The [exploratory checks](Pocket-validation.md) remain disabled pending independent validation.

In the Library, the table keeps the score for the representative pose. When you change **구조 · 포켓** in the viewer, the 3D model and its measurements change together.

In Excel, **동일 포켓·등급 내 순위** ranks accepted compounds within one structure, pocket and identity review tier. CSV keeps the field name `tier_rank`. Re-exporting older runs with several pockets can change rank numbers. Stored scores stay the same.

**이전 기록 · 포즈 해시 미기록** marks a legacy pose without a saved pose checksum. The app checks the receptor, identifiers and score. It leaves the original component overlap unassessed.

## Compare with the original structure

Expand **원본 구조 확인** after choosing a pocket. In the results, use **원본 구조 검토** to show the original ligand, nearby water or other components. Select a component under **성분별 거리 보기** to zoom in. The spheres show deposited heavy atoms. Distances refer to the closest pair of heavy atoms between the component and the selected pose.

The view covers components within 5 Å of the pocket and any others overlapping the pose within 1.8 Å. The comparison uses the first model, blank or A alternate locations and occupancy ≥ 0.5. A tied reference assignment is flagged for review. A nearby organic component may be an additive. The annotation does not change scores or establish competition. Missing evidence is marked **미평가** (unassessed).

The **구조 검토** Excel sheet describes representative poses. The viewer follows the selected comparison pocket. In Research notes, **새 보고서 만들기** saves a separate annotated copy of an older report when the source files are available.

## What the numbers mean

- **Vina (kcal/mol)** estimates how favorable a pose is. Compare scores only within the same protein structure and pocket under the same settings. A lower score is more favorable in the model. Experimental binding and activity require separate measurements.
- **Pose RMSD (Å)** describes how much the predicted poses differ from one another. A small value alone cannot establish agreement with an experimental structure.
- **제거된 성분과 위치 겹침** lists components removed during receptor preparation that overlap the representative pose. Review their positions in the original structure. This annotation leaves scores and ranks unchanged.
- **미기록** means the value was not saved. **미탐색** means the compound was not evaluated. Neither means zero.

Report files are saved while the next calculation runs. If saving fails, open **연구노트** and click **보고서 다시 만들기**. CSV exports prefix formula-like text with an apostrophe. Numeric scores retain their sign and value.

## Comparing representative poses

**Vina LE** divides the negative of the Vina score by the number of heavy atoms in the docking input. Small compounds can score well by this measure. Read it alongside the original score.

**동일 포켓 상대 점수** shows how far the score falls below the group mean, in population standard deviations. A positive value means a lower Vina score. The group includes matching, accepted representative poses from the same run, structure and pocket before display filters. Check the group size. Identical scores or a single result leave this value blank. The value can change during a run.

**표준 필터 제외 사유** lists the standard filters a compound in a loose panel would fail in the same library release. These annotations leave the original ranking unchanged.

## Projects and 3D images

Open **연구노트** to search both workbench and library runs. Expand **실험 메모**, enter your project and notes, then press **저장**. The text export includes saved notes for every matching run in the selected order. Notes stay separate from the Excel and HTML reports.

In the library viewer or offline HTML report, open **측정 · 시점 · 이미지 저장**. Use **거리 측정** and click two atom centers. The distance in Å comes from the displayed model. Save and restore a view within the same pose, or export a PNG up to 2,400 pixels on the long side.

## Back up your data

Stop the server. In the Windows installation folder, run `.\PocketDock.cmd --backup "$HOME\PocketDock-$(Get-Date -Format yyyyMMdd).zip"` in PowerShell. To restore your own archive to a new folder, use `.\PocketDock.cmd --restore "$HOME\PocketDock-$(Get-Date -Format yyyyMMdd).zip" "$HOME\PocketDock-restored"`. On macOS or Linux, replace `.\PocketDock.cmd` with `.venv/bin/python research_backup.py` and use forward slashes in paths. Keep backups private. Restoration leaves the active data folder unchanged.
