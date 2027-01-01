# KINGDOM HEARTS II FINAL MIX (`010090C022978003`)

Program 3 of [Kingdom Hearts HD 1.5 + 2.5 ReMIX](../010090C022978000/README.md), version 1.0.0. See the collection note for the Mac checks.

## Found on this game

- [Exit request handling section (`MSG_EXIT` / `LockExit`)](../../../docs/reference/services.md#exit-request-handling-section-msg_exit--lockexit): the game buffers saves in memory between periodic flushes and commits them upon receiving `AppletMessage` `4` (`ExitRequest`) inside `nn::oe::EnterExitRequestHandlingSection` / `LeaveExitRequestHandlingSection` ([issue #4008](https://github.com/seedds/nxnative/issues/4008)).
- [Consecutive Vulkan render passes on the same attachments](../../../docs/reference/rendering.md#consecutive-vulkan-render-passes-on-the-same-attachments): battle effects are a render pass each, 100 to 300 a frame in the reporter's captures. Checked on Mac (Apple M6) through the opening into 3D Twilight Town with pass joining on and off (zero `[RED]` lines, matching output); effect-heavy combat and iOS remain unchecked on this implementation ([issue #1026](https://github.com/seedds/nxnative/issues/1026)).
