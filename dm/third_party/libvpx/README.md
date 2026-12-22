# libvpx (VP8 / VP9 decoder subset)

The VP8 and VP9 decoders from libvpx v1.17.0 (upstream commit `6df3ec3`, 2026-08-20), with the local row-MT OOM rollback fix below. Upstream: <https://chromium.googlesource.com/webm/libvpx> (mirror <https://github.com/webmproject/libvpx>).
License: BSD 3-Clause, see `LICENSE`; the patent grant is in `PATENTS`, the authors in `AUTHORS`.
The host decodes the games' VP8 and VP9 movies with it (`dm/host/hle_movie.c`, Fire Emblem Engage's cutscenes and Pokemon Brilliant Diamond's opening movies). `dm/host/Makefile` builds every `.c` here into `gen/vpx/libvpx.a`; the iOS build compiles the same files (`dm/ios/tools/gen_build.py` reads them from the Makefile).

Only the files that build needs are kept: the 116 sources libvpx's own build compiles for this configuration, and the headers they include. `config/` holds what `configure` generated (`vpx_config.h`, `vpx_version.h`, the `*_rtcd.h` dispatch headers). One arm64 configuration serves Mac and iOS; NEON is used directly, with no run-time CPU detection. To regenerate, run in an empty directory:

```
<libvpx>/configure --target=arm64-darwin24-gcc --enable-vp8-decoder --disable-vp8-encoder --enable-vp9-decoder --disable-vp9-encoder \
  --disable-examples --disable-tools --disable-docs --disable-unit-tests --disable-runtime-cpu-detect \
  --disable-neon-dotprod --disable-neon-i8mm --disable-sve --disable-sve2 --disable-webm-io --disable-libyuv \
  --disable-install-docs --disable-install-bins
make libvpx.a V=1
```

The `-c` lines of that build give the source list (without the generated `vpx_config.c`), and the `.d` files give the headers.

Local change (GitHub issue #4296): `vp9_dec_alloc_row_mt_mem` (`vp9/decoder/vp9_decoder.c`) rolls back partial allocations via `vp9_dec_free_row_mt_mem` on allocation failure instead of leaving `num_sbs`/`num_jobs` populated with `NULL` `recon_map`/`dqcoeff`/`eob`/`partition`/`thread_data` pointers (which caused a subsequent same-size frame to skip reallocation and `memset(NULL, ...)` in `decode_tiles_row_wise_mt`); `vp9_dec_free_row_mt_mem` resets `num_jobs` and `num_sbs` to `0`, `vp9_jobq_alloc` (`vp9/decoder/vp9_decodeframe.c`) deinits and clears `jobq_buf`/`jobq_size` before resizing, and `vp9_decoder_remove` guards `vp9_jobq_deinit` on `jobq_buf != NULL`. Regression test: `make -C dm/host/tests GAME=010015100B514000 build/t_movie_vpx && dm/host/tests/build/t_movie_vpx`.
