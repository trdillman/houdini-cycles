/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "scene_sync_recovery.h"
#include <iostream>
#include <stdexcept>
#include <thread>

namespace {
void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}
}

int main()
{
  try {
    // Real native Progress and the production publication path. The baseline
    // branch is retained solely to reproduce pre-refresh behavior in the
    // isolated native A/B contract; installed-runtime proof is a separate gate.
    hdcycles::SceneSyncErrors simultaneous;
    ccl::Progress remaining;
    hdcycles::RecordSceneSyncFailure(simultaneous, "/a", remaining, "bad material A");
    hdcycles::RecordSceneSyncFailure(simultaneous, "/b", remaining, "bad material B");
    simultaneous.Clear("/a");
#ifdef CCL_PROGRESS_OWNED_ERROR_REFRESH_VERSION
    Require(hdcycles::RefreshSceneSyncFailure(simultaneous, remaining, false),
            "Remaining graph error diagnostic was not refreshed");
#else
    hdcycles::PublishSceneSyncFailure(remaining, simultaneous.FirstError());
#endif
    Require(remaining.get_error_message() == "bad material B",
            "Fixed prim A still hides the remaining rejected prim B");
    Require(remaining.get_error() && remaining.get_cancel() &&
            remaining.get_cancel_message() == "bad material B",
            "Diagnostic refresh reopened rendering or lost native automatic cancellation");
#ifdef CCL_PROGRESS_OWNED_ERROR_REFRESH_VERSION
    remaining.set_cancel("Artist requested cancellation");
    simultaneous.Set("/0", "different rejected light");
    Require(!hdcycles::RefreshSceneSyncFailure(simultaneous, remaining, false) &&
            remaining.get_error_message() == "bad material B" &&
            remaining.get_cancel_message() == "Artist requested cancellation",
            "Diagnostic refresh replaced independent artist cancellation");
    for (const char *unowned : {"checkpoint identity mismatch", "output write failed", "device allocation failed"}) {
      remaining.set_error(unowned);
      Require(!hdcycles::RefreshSceneSyncFailure(simultaneous, remaining, false) &&
              remaining.get_error_message() == unowned && remaining.get_cancel_message() == unowned,
              "Diagnostic refresh replaced unrelated terminal renderer failure");
    }
    remaining.set_error("bad material B");
    Require(!hdcycles::RefreshSceneSyncFailure(simultaneous, remaining, true) &&
            remaining.get_error_message() == "bad material B", "Device failure allowed owned-error refresh");
    simultaneous.Clear("/0");
    simultaneous.Clear("/b");
    Require(hdcycles::ClearResolvedSceneSyncFailure(simultaneous, remaining, false),
            "All corrected prims did not recover refreshed native error");
    Require(!remaining.get_error() && !remaining.get_cancel(), "Refreshed error did not clear after all fixes");
    for (int iteration = 0; iteration < 100; ++iteration) {
      ccl::Progress racing;
      racing.set_error("owned error A");
      std::thread cancel([&]() { racing.set_cancel("Concurrent artist cancellation"); });
      racing.replace_error_if_owned("owned error A", "owned error B");
      cancel.join();
      Require(racing.get_error() && racing.get_cancel() &&
              racing.get_cancel_message() == "Concurrent artist cancellation",
              "Atomic diagnostic refresh lost concurrent artist cancellation");
    }
#endif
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
