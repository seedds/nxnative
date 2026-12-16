# MFXSwitch Runtime SDK

This is the model-free macOS static runtime (MFXSwitch v2, runtime ABI 4) from
[FSR4Mac revision 6699690](https://github.com/pikandchute/fsr4-native-macos/tree/669969064ae077645799088449487193f3d76fa2/src/runtime).
The [MIT license](LICENSE) applies to the runtime. This directory contains no
provider implementation, model resources or iOS archive.

The [build script](build.sh) exports the pinned runtime sources from a local
FSR4Mac Git repository, builds only the universal macOS runtime target and
copies its public header and archive. From this directory, run
`bash build.sh /path/to/fsr4-native-macos`. The checkout can be on another
branch as long as it contains the pinned commit.

Built with Xcode 27.2 (27B52), arm64 and x86_64, minimum macOS 26.
The SHA-256 sums for this build are

```text
45c31c86a81736b3d27cc444aecd9055034d7ba00b6e8264efb70d926e73eae7  lib/libMFXSwitchRuntime.a
1e2ed93a99f87941ec9bcecf416b9c7f5c07ad7385a3dbd0127ddf6971328874  include/MFXSwitchRuntime.h
```
