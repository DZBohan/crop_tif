# crop_tif.py

Losslessly crops a rectangular region out of a large TIF into a new, smaller TIF file, at the source's full original resolution — no resampling and no compression. Useful when a microscope scan is much larger than the actual ROI: cropping down early saves storage and speeds up loading, without discarding any pixel detail within the kept region.

Reads the source file read-only; the original TIF is never modified. Each run creates a dedicated output folder containing the cropped TIF plus two PNG preview thumbnails — one of the full original image, one of the cropped region — so the crop location and content can be sanity-checked at a glance, and results from different crops don't mix together.

## Setup

Dependencies: `tifffile`, `numpy`, `zarr`, `Pillow`

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install tifffile numpy zarr Pillow imagecodecs
```

## Usage

```bash
./.venv/bin/python crop_tif.py X1 X2 Y1 Y2 [--tif TIF_PATH] [--out OUT_DIR] [--thumb-max-dim 800]
```

The crop region is given as four cut positions, each an integer from 0 to 10, marking cuts in tenths of the image's width/height (0 = left/top edge, 10 = right/bottom edge):

| Argument | Meaning |
| --- | --- |
| `X1` | first (left) vertical cut, at `X1/10` of the width |
| `X2` | second (right) vertical cut, at `X2/10` of the width — must be greater than `X1` |
| `Y1` | first (top) horizontal cut, at `Y1/10` of the height |
| `Y2` | second (bottom) horizontal cut, at `Y2/10` of the height — must be greater than `Y1` |

The kept region is `x ∈ [X1/10, X2/10) * width`, `y ∈ [Y1/10, Y2/10) * height`. The script exits with an error if any value is outside 0–10, if `X1 >= X2`, or if `Y1 >= Y2` (a zero-width/height crop is rejected). A cut value of `0` or `10` lands exactly on the image edge, so it removes nothing from that side.

| Option | Default | Description |
| --- | --- | --- |
| `--tif` | the single `.tif`/`.tiff` file in the current directory | Path to the source TIF file |
| `--out` | `<source_stem>_crop_x{X1}-{X2}_y{Y1}-{Y2}/` next to the source file | Output directory created for this crop |
| `--thumb-max-dim` | `800` | Max width/height in pixels for the before/after PNG thumbnails |

### Example

Keep the middle 40% of the width and the bottom 50% of the height:

```bash
./.venv/bin/python crop_tif.py 3 7 5 10
```

## Output

```
Source: dls093-7_20260709_Stitching_c1-3.tif
Source size: width=68867, height=63146
Crop region: x=[20660, 27547) width=6887, y=[18944, 25258) height=6314
Estimated output size: 0.12 GB (uncompressed)
Output directory: dls093-7_20260709_Stitching_c1-3_crop_x3-4_y3-4
Before-crop thumbnail: dls093-7_20260709_Stitching_c1-3_crop_x3-4_y3-4/before.png (800x733)
  tile 42/42
Done. Wrote dls093-7_20260709_Stitching_c1-3_crop_x3-4_y3-4/crop.tif (0.16 GB)
After-crop thumbnail: dls093-7_20260709_Stitching_c1-3_crop_x3-4_y3-4/after.png (800x733)
```

Before writing, the script estimates the uncompressed output size and checks it against free disk space at the destination, aborting with an error rather than filling the disk if there isn't enough room.

Each run creates the output directory (`--out`, or the default name next to the source file) and writes three files into it:

```
<out_dir>/crop.tif      the cropped TIF, lossless, full original resolution
<out_dir>/before.png    thumbnail of the full original image
<out_dir>/after.png     thumbnail of the cropped region
```

Both thumbnails are capped at `--thumb-max-dim` pixels on the longer side (default 800). If `--out` points at a directory that already exists (e.g. re-running the same crop), its `crop.tif`/`before.png`/`after.png` are overwritten; other files in that directory are left alone.

## Implementation notes

- Cut positions are converted to pixel bounds with `round(width * x / 10)` (and likewise for height), so the crop lands on exact pixel boundaries even when the dimension isn't a multiple of 10.
- For tiled sources (the common case for large scans), the crop is streamed tile-by-tile: each output tile is read lazily from the source via `series.aszarr()` and written immediately with `tifffile.TiffWriter.write()` fed by a generator, so the full crop is never held in memory at once. Edge tiles that extend past the crop boundary are zero-padded automatically by `tifffile`.
- The output tile shape matches the source's (`page.tilelength`, `page.tilewidth`), since these are already valid TIFF tile dimensions (multiples of 16).
- `compression=None` is passed explicitly, so the output is written uncompressed — pixel-for-pixel identical to the corresponding region of the source (verified byte-for-byte during development).
- The output is always written as BigTIFF (`bigtiff=True`). Classic TIFF caps file offsets at 4GB, which uncompressed crops of these scans exceed easily — writing without this flag crashes with `struct.error: 'I' format requires 0 <= number <= 4294967295` once the file passes ~4GB. The source files here are already BigTIFF, so this matches their format.
- The source's `XResolution`/`YResolution`/`ResolutionUnit` tags are copied to the output, so the pixel scale (e.g. pixels/cm) is unchanged even though the image now covers a smaller area.
- If the source is not tiled (strip-based), the script falls back to reading the whole crop into memory in one call before writing — this only matters for non-tiled inputs, which is not the case for the example file in this repo.
- The "before" thumbnail uses the source's smallest built-in pyramid level if it has one (common for scanner-produced multi-resolution TIFFs), so it's generated almost instantly without decoding the full-resolution image. The "after" thumbnail is built by reading the freshly written crop back in row blocks (bounded to roughly 150MB per block), so it also never requires holding the full crop in memory.
- `find_default_tif()` is imported from [`inspect_tif.py`](inspect_tif.py) (documented in [README.md](README.md)) so both scripts resolve the default input file the same way.
