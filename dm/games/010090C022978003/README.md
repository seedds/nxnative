# KINGDOM HEARTS II FINAL MIX (`010090C022978003`)

Program 3 of [Kingdom Hearts HD 1.5 + 2.5 ReMIX](../010090C022978000/README.md), version 1.0.0. See the collection note for the Mac checks.

## Found on this game

- [Exit request handling section (`MSG_EXIT` / `LockExit`)](../../../docs/reference/services.md#exit-request-handling-section-msg_exit--lockexit): the game buffers saves in memory between periodic flushes and commits them upon receiving `AppletMessage` `4` (`ExitRequest`) inside `nn::oe::EnterExitRequestHandlingSection` / `LeaveExitRequestHandlingSection` ([issue #4008](https://github.com/seedds/nxnative/issues/4008)).
