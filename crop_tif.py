"""
Losslessly crop a rectangular region out of a large TIF image into a new
TIF file, at full original resolution (no resampling, no compression).

The crop region is specified as four cut positions in tenths of the image
size, each an integer from 0 to 10 (0 = left/top edge, 10 = right/bottom edge):

    x1  first (left) vertical cut, at x1/10 of the width
    x2  second (right) vertical cut, at x2/10 of the width   (x2 > x1)
    y1  first (top) horizontal cut, at y1/10 of the height
    y2  second (bottom) horizontal cut, at y2/10 of the height (y2 > y1)

The kept region is x in [x1/10, x2/10) * width, y in [y1/10, y2/10) * height.

Writes the cropped TIF plus two PNG preview thumbnails (one of the full
original image, one of the cropped region) into a dedicated output folder,
so results from different crops don't mix together.

Usage:
    python crop_tif.py X1 X2 Y1 Y2 [--tif TIF_PATH] [--out OUT_DIR] [--thumb-max-dim 800]

Example: keep the middle 40% horizontally and the bottom 50% vertically:
    python crop_tif.py 3 7 5 10
"""

import argparse
import math
import os
import shutil

import numpy as np
import tifffile
import zarr
from PIL import Image

from inspect_tif import find_default_tif


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("x1", type=int, help="First vertical cut, integer 0-10 (at x1/10 of width)")
    parser.add_argument("x2", type=int, help="Second vertical cut, integer 0-10 (at x2/10 of width), must be > x1")
    parser.add_argument("y1", type=int, help="First horizontal cut, integer 0-10 (at y1/10 of height)")
    parser.add_argument("y2", type=int, help="Second horizontal cut, integer 0-10 (at y2/10 of height), must be > y1")
    parser.add_argument("--tif", dest="tif_path", default=None, help="Path to the source TIF file")
    parser.add_argument(
        "--out",
        dest="out_dir",
        default=None,
        help="Output directory to create for this crop (default: <source_stem>_crop_x{X1}-{X2}_y{Y1}-{Y2}/ next to the source file)",
    )
    parser.add_argument(
        "--thumb-max-dim",
        type=int,
        default=800,
        help="Max width/height in pixels for the before/after PNG thumbnails (default: 800)",
    )
    return parser.parse_args()


def default_out_dir(tif_path, args):
    stem, _ext = os.path.splitext(tif_path)
    return f"{stem}_crop_x{args.x1}-{args.x2}_y{args.y1}-{args.y2}"


def build_index(axes, y0, y1, x0, x1):
    index = []
    for ax in axes:
        if ax == "Y":
            index.append(slice(y0, y1))
        elif ax == "X":
            index.append(slice(x0, x1))
        elif ax == "S":
            index.append(slice(None))
        else:
            index.append(0)
    return tuple(index)


def pick_smallest_level(g):
    """Given a zarr array or a multi-resolution group (as returned by
    tifffile's series.aszarr()), return the lowest-resolution array."""
    if hasattr(g, "keys"):
        arrays = {k: g[k] for k in g.keys()}
        key = min(arrays, key=lambda k: arrays[k].shape[0] * arrays[k].shape[1])
        return arrays[key]
    return g


def make_thumbnail(z_arr, axes, y0, y1, x0, x1, dtype, channels, max_dim):
    """Build a downsized PIL image of region [y0:y1, x0:x1] of z_arr,
    reading it in row blocks so the full-resolution region is never held
    in memory at once."""
    height = y1 - y0
    width = x1 - x0
    scale = min(max_dim / width, max_dim / height, 1.0)
    thumb_w = max(1, round(width * scale))
    thumb_h = max(1, round(height * scale))

    bytes_per_row = width * (channels or 1) * dtype.itemsize
    block_rows = max(1, min(height, int(150 * 1024**2 / bytes_per_row)))

    strips = []
    for by0 in range(y0, y1, block_rows):
        by1 = min(by0 + block_rows, y1)
        block = np.asarray(z_arr[build_index(axes, by0, by1, x0, x1)])
        strip_h = max(1, round((by1 - by0) * scale))
        strip_img = Image.fromarray(block).resize((thumb_w, strip_h), Image.LANCZOS)
        strips.append(np.asarray(strip_img))

    thumb_arr = np.concatenate(strips, axis=0)
    thumb_img = Image.fromarray(thumb_arr)
    if thumb_img.size != (thumb_w, thumb_h):
        thumb_img = thumb_img.resize((thumb_w, thumb_h), Image.LANCZOS)
    return thumb_img


def main():
    args = parse_args()

    for name, v in (("x1", args.x1), ("x2", args.x2), ("y1", args.y1), ("y2", args.y2)):
        if not (0 <= v <= 10):
            raise SystemExit(f"{name}={v} is out of range; each cut must be an integer between 0 and 10.")
    if args.x1 >= args.x2:
        raise SystemExit(f"x1 ({args.x1}) must be less than x2 ({args.x2}).")
    if args.y1 >= args.y2:
        raise SystemExit(f"y1 ({args.y1}) must be less than y2 ({args.y2}).")

    tif_path = args.tif_path or find_default_tif()
    out_dir = args.out_dir or default_out_dir(tif_path, args)
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "crop.tif")
    before_path = os.path.join(out_dir, "before.png")
    after_path = os.path.join(out_dir, "after.png")

    with tifffile.TiffFile(tif_path) as tif:
        series = tif.series[0]
        page = series.pages[0]
        axes = series.axes
        dims = dict(zip(axes, series.shape))
        width = dims.get("X")
        height = dims.get("Y")
        channels = dims.get("S")

        if width is None or height is None:
            raise SystemExit(f"Could not resolve width/height from axes={axes}, shape={series.shape}.")

        x_start = round(width * args.x1 / 10)
        x_end = round(width * args.x2 / 10)
        y_start = round(height * args.y1 / 10)
        y_end = round(height * args.y2 / 10)
        crop_w = x_end - x_start
        crop_h = y_end - y_start
        if crop_w <= 0 or crop_h <= 0:
            raise SystemExit("Computed crop region has zero size; check the cut values.")

        dtype = series.dtype
        bytes_per_pixel = dtype.itemsize * (channels or 1)
        estimated_bytes = crop_w * crop_h * bytes_per_pixel
        free_bytes = shutil.disk_usage(out_dir).free
        if estimated_bytes > free_bytes:
            raise SystemExit(
                f"Not enough free disk space: crop is ~{estimated_bytes / 1024**3:.2f} GB uncompressed, "
                f"but only {free_bytes / 1024**3:.2f} GB is available at {out_path}."
            )

        # Preserve the source's resolution tags so pixel scale (e.g. pixels/cm) is unchanged
        tags = page.tags
        res_x = tags.get("XResolution")
        res_y = tags.get("YResolution")
        unit = tags.get("ResolutionUnit")
        resolution = (res_x.value, res_y.value) if res_x is not None and res_y is not None else None
        resolutionunit = unit.value if unit is not None else None

        print(f"Source: {tif_path}")
        print(f"Source size: width={width}, height={height}")
        print(
            f"Crop region: x=[{x_start}, {x_end}) width={crop_w}, "
            f"y=[{y_start}, {y_end}) height={crop_h}"
        )
        print(f"Estimated output size: {estimated_bytes / 1024**3:.2f} GB (uncompressed)")
        print(f"Output directory: {out_dir}")

        if channels:
            out_shape = (crop_h, crop_w, channels)
            photometric = "rgb" if channels == 3 else ("minisblack" if channels == 1 else None)
        else:
            out_shape = (crop_h, crop_w)
            photometric = "minisblack"

        store = series.aszarr()
        g = zarr.open(store, mode="r")
        z = g["0"] if hasattr(g, "keys") else g

        # "Before" thumbnail: downsample the whole original image. Use the
        # smallest pyramid level if the source has one, so this is fast and
        # doesn't require decoding the full-resolution image.
        level_arr = pick_smallest_level(g)
        level_dims = dict(zip(axes, level_arr.shape))
        level_w = level_dims.get("X")
        level_h = level_dims.get("Y")
        before_img = make_thumbnail(level_arr, axes, 0, level_h, 0, level_w, dtype, channels, args.thumb_max_dim)
        before_img.save(before_path)
        print(f"Before-crop thumbnail: {before_path} ({before_img.width}x{before_img.height})")

        try:
            if page.is_tiled:
                tile_h, tile_w = page.tilelength, page.tilewidth
                n_tiles_y = math.ceil(crop_h / tile_h)
                n_tiles_x = math.ceil(crop_w / tile_w)
                total_tiles = n_tiles_y * n_tiles_x

                def tile_generator():
                    count = 0
                    for ty in range(n_tiles_y):
                        ty0 = y_start + ty * tile_h
                        ty1 = min(ty0 + tile_h, y_end)
                        for tx in range(n_tiles_x):
                            tx0 = x_start + tx * tile_w
                            tx1 = min(tx0 + tile_w, x_end)
                            block = np.asarray(z[build_index(axes, ty0, ty1, tx0, tx1)])
                            count += 1
                            if count % 200 == 0 or count == total_tiles:
                                print(f"  tile {count}/{total_tiles}")
                            yield block

                # Read and write tile-by-tile: never holds the full crop in memory,
                # since incomplete edge tiles are zero-padded by tifffile automatically.
                # bigtiff=True: classic TIFF caps file offsets at 4GB, which a large
                # crop can easily exceed (the source itself is already BigTIFF).
                with tifffile.TiffWriter(out_path, bigtiff=True) as tw:
                    tw.write(
                        tile_generator(),
                        shape=out_shape,
                        dtype=dtype,
                        tile=(tile_h, tile_w),
                        photometric=photometric,
                        compression=None,
                        resolution=resolution,
                        resolutionunit=resolutionunit,
                    )
            else:
                print("Source is not tiled; reading the full crop into memory (may use significant RAM).")
                patch = np.asarray(z[build_index(axes, y_start, y_end, x_start, x_end)])
                tifffile.imwrite(
                    out_path,
                    patch,
                    bigtiff=True,
                    photometric=photometric,
                    compression=None,
                    resolution=resolution,
                    resolutionunit=resolutionunit,
                )
        finally:
            store.close()

    out_size = os.path.getsize(out_path) / 1024**3
    print(f"Done. Wrote {out_path} ({out_size:.2f} GB)")

    # "After" thumbnail: downsample the freshly written crop, read back from
    # the output file in row blocks so it's never fully loaded into memory.
    with tifffile.TiffFile(out_path) as tif_out:
        out_series = tif_out.series[0]
        out_axes = out_series.axes
        out_dims = dict(zip(out_axes, out_series.shape))
        out_store = out_series.aszarr()
        try:
            out_g = zarr.open(out_store, mode="r")
            out_z = out_g["0"] if hasattr(out_g, "keys") else out_g
            after_img = make_thumbnail(
                out_z, out_axes, 0, out_dims.get("Y"), 0, out_dims.get("X"), dtype, channels, args.thumb_max_dim
            )
        finally:
            out_store.close()
    after_img.save(after_path)
    print(f"After-crop thumbnail: {after_path} ({after_img.width}x{after_img.height})")


if __name__ == "__main__":
    main()
