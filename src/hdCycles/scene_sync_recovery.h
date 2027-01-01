/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "scene_sync_errors.h"
#include "util/progress.h"

namespace hdcycles {

// Publishing a scene failure must not replace a prior renderer error or user cancel.
inline bool PublishSceneSyncFailure(ccl::Progress &progress, const std::string &message)
{
  return progress.set_error_if_clear(message);
}

// Shared rejection seam for materials, analytic lights and geometry lights.
// Keep ownership recorded even when a prior terminal failure prevents publication.
inline bool RecordSceneSyncFailure(SceneSyncErrors &errors, const std::string &owner,
                                  ccl::Progress &progress, const std::string &message)
{
  errors.Set(owner, message);
  return PublishSceneSyncFailure(progress, message);
}

// Call only after Session::wait, with the lifecycle lock held and no scene lock.
// Progress::set_error owns a matching automatic cancel. Its atomic API clears
// that pair while preserving a later independent cancel or replacement error.
inline bool ClearResolvedSceneSyncFailure(SceneSyncErrors &errors, ccl::Progress &progress,
                                         const bool device_error)
{
  if (device_error) return false;
  const std::string resolved = progress.get_error_message();
  if (!errors.Resolved(resolved) || !progress.clear_error_if_owned(resolved)) return false;
  errors.RetireResolved(resolved);
  return true;
}

}  // namespace hdcycles
