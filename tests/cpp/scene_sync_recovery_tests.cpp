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
    for (const char *owner : {"/material/translated", "/material/native", "/light", "/geometry-light"}) {
      for (const char *failure : {"checkpoint identity mismatch", "device allocation failed", "output write failed"}) {
        ccl::Progress existing;
        hdcycles::SceneSyncErrors rejected;
        existing.set_error(failure);
        Require(!hdcycles::RecordSceneSyncFailure(rejected, owner, existing, "rejected graph"),
                "Producer replaced an earlier terminal failure");
        Require(rejected.FirstError() == "rejected graph", "Producer failed to record rejected graph ownership");
        rejected.Clear(owner);
        Require(!hdcycles::ClearResolvedSceneSyncFailure(rejected, existing, false),
                "Correcting rejected producer erased earlier terminal failure");
        Require(existing.get_error_message() == failure && existing.get_cancel_message() == failure,
                "Producer modified an earlier terminal failure");
      }
      ccl::Progress cancelled;
      hdcycles::SceneSyncErrors rejected;
      cancelled.set_cancel("User cancellation");
      Require(!hdcycles::RecordSceneSyncFailure(rejected, owner, cancelled, "rejected graph"),
              "Producer replaced an independent user cancellation");
      rejected.Clear(owner);
      Require(!hdcycles::ClearResolvedSceneSyncFailure(rejected, cancelled, false) &&
              !cancelled.get_error() && cancelled.get_cancel_message() == "User cancellation",
              "Correcting rejected producer erased independent cancellation");
      ccl::Progress clean;
      Require(hdcycles::RecordSceneSyncFailure(rejected, owner, clean, "rejected graph"),
              "Producer did not publish initial graph rejection");
      rejected.Clear(owner);
      Require(hdcycles::ClearResolvedSceneSyncFailure(rejected, clean, false),
              "Producer could not recover its initial graph rejection");
    }
    std::cout << "Native Progress scene recovery and terminal-failure ownership passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
