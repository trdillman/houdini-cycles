/* SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
 * SPDX-License-Identifier: Apache-2.0 */
#include "scene_sync_errors.h"
#include <iostream>

int main()
{
  hdcycles::SceneSyncErrors errors;
  errors.Set("/material", "invalid material");
  errors.Set("/light", "invalid filter");
  errors.Clear("/unrelated");
  if (errors.FirstError() != "invalid filter") return 1;
  errors.Clear("/light");
  if (errors.FirstError() != "invalid material") return 2;
  errors.Set("/material", "updated failure");
  if (errors.FirstError() != "updated failure") return 3;
  errors.Clear("/material");
  if (!errors.FirstError().empty()) return 4;
  if (!errors.Resolved("updated failure") || errors.Resolved("unrelated device failure")) return 5;
  errors.RetireResolved("updated failure");
  if (errors.Resolved("updated failure")) return 6;
  errors.Set("/a", "error a");
  const std::string published = errors.FirstError();
  errors.Set("/b", "error b");
  errors.Clear("/a");
  errors.Clear("/b");
  if (!errors.Resolved(published)) return 7;
  errors.RetireResolved(published);
  if (errors.Resolved("error b")) return 8;
  std::cout << "Scene translation failure ownership and recovery passed\n";
  return 0;
}
