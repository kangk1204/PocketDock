# Reading PocketDock results

[Back to PocketDock](../README.md) · [한국어](Reference-KO.md#화면과-결과-확인)

## One compound

In **워크벤치** (Workbench), open **실행 기록** (Run history) and choose your run. A **pose** is the predicted position and orientation of the compound in a protein pocket. Check the protein and pocket IDs before comparing poses.

If you already know the four-character PDB ID, search for it in Workbench or choose **직접 검색** (Direct search) in Library. Select the matching human protein and confirm the pocket number. Search covers the local HOTPocket catalog.

Expand **구조와 포켓** (Structure and pocket) to check the selected residues and any missing coordinates. In Workbench results, **탐색 범위 보기** (Show search box) draws the saved search region around the protein when available.

## A panel of compounds

1. Open **라이브러리** (Library) → **실행 기록과 분석** (Runs and analysis). Select your run.
2. Choose **결과 묶음 (.zip)** and extract the files. Open the HTML report in Edge or Chrome to explore the 3D poses offline. Open the Excel file to review the full table and run settings.
3. If the table includes several pockets, select one under **대표 구조와 포켓** to sort by score. Click a compound to see its pose.

The table keeps the score for the representative pose. When you change **구조 · 포켓** in the viewer, the 3D model and its measurements change together.

## What the numbers mean

- **Vina (kcal/mol)** estimates how favorable a pose is. Compare scores only within the same protein structure and pocket under the same settings. A lower score is more favorable in the model. Experimental binding and activity require separate measurements.
- **Pose RMSD (Å)** describes how much the predicted poses differ from one another. A small value alone cannot establish agreement with an experimental structure.
- **미기록** means the value was not saved. **미탐색** means the compound was not evaluated. Neither means zero.
