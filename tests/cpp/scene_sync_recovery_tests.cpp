/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "scene_sync_recovery.h"
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
}

int main()
{
  try {
    hdcycles::SceneSyncErrors errors;
    ccl::Progress progress;
    errors.Set("/material", "bad material");
    Require(hdcycles::PublishSceneSyncFailure(progress, errors.FirstError()), "Initial scene failure not published");
    Require(progress.get_error() && progress.get_cancel(), "Native Progress error must cancel render");
    Require(!hdcycles::ClearResolvedSceneSyncFailure(errors, progress, false),
            "Uncorrected material was recovered");
    errors.Set("/light", "bad filter");
    errors.Clear("/material");
    errors.Clear("/light");
    Require(hdcycles::ClearResolvedSceneSyncFailure(errors, progress, false),
            "Corrected multi-prim scene could not clear native automatic error cancellation");
    Require(!progress.get_error() && !progress.get_cancel(), "Native owned error pair was not cleared");
    Require(!errors.Resolved("bad filter"), "Resolved error ownership was not retired");
    errors.Set("/material", "bad material");
    progress.set_error("bad material");
    errors.Clear("/material");
    progress.set_cancel("User requested cancellation");
    Require(!hdcycles::PublishSceneSyncFailure(progress, "bad filter"), "Scene failure replaced user cancellation");
    Require(!hdcycles::ClearResolvedSceneSyncFailure(errors, progress, false) && progress.get_cancel(),
            "Independent user cancellation was erased");
    Require(progress.get_cancel_message() == "User requested cancellation", "User cancel reason changed");
    progress.set_error("bad material");
    Require(!hdcycles::ClearResolvedSceneSyncFailure(errors, progress, true), "Device error was erased");
    Require(progress.get_error() && progress.get_cancel(), "Device failure did not remain terminal");
    for (const char *unowned : {"device allocation failed", "checkpoint identity mismatch", "output write failed"}) {
      progress.set_error(unowned);
      Require(!hdcycles::PublishSceneSyncFailure(progress, "bad material"), "Scene failure replaced renderer failure");
      Require(!hdcycles::ClearResolvedSceneSyncFailure(errors, progress, false), "Unowned renderer failure was erased");
      Require(progress.get_error_message() == unowned && progress.get_cancel(), "Unowned error was modified");
    }
    progress.set_error("bad material");
    Require(hdcycles::ClearResolvedSceneSyncFailure(errors, progress, false), "Resolved retry could not recover");
    std::cout << "Native Progress scene recovery and terminal-failure ownership passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
