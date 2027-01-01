// SPDX-License-Identifier: Apache-2.0
// These tests execute the shipped OSL compiler and its actual GPU table format.
#include "scene/film.h"
#include <algorithm>
#include <iostream>
#include <stdexcept>

using namespace ccl;

static void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

static uint Step(const LpeTables &t, uint state, LpeEventKind event, int tag = 0, int label = 0)
{
  if (state == LPE_STATE_DEAD) return state;
  const int cls = (int(event) * t.num_tags() + tag) * t.num_labels + label;
  return t.transition.at(state * t.num_classes() + cls);
}

static bool Accepts(const LpeTables &t, uint state, int offset, int flags = LPE_RULE_NORMAL)
{
  if (state == LPE_STATE_DEAD) return false;
  const auto range = t.rule_range.at(state);
  for (uint i = range.x; i < range.x + range.y; ++i)
    if (t.rule[i].x == offset && (t.rule[i].y & flags)) return true;
  return false;
}

int main()
{
  try
  {
    LpeTables t;
    vector<string> errors;
    lpe_compile({{ustring("C<RD'wall'><RG>+<L.'key light'>"), 0},
                 {ustring("C<RD><L.'key light'>"), 3},
                 {ustring("C<RG.'coat'>L"), 6},
                 {ustring("C<TD.'sss'>L"), 9},
                 {ustring("unoccluded;C<RD>L"), 12},
                 {ustring("holdout;C<RD>L"), 15},
                 {ustring("holdoutcoverage;C"), 18},
                 {ustring("!C<TG>*B"), 21},
                 {ustring("CL"), 24}, {ustring("CO"), 27}}, t, &errors);
    Require(std::all_of(errors.begin(), errors.end(), [](const string &e) { return e.empty(); }),
            "valid arbitrary expressions failed compilation");
    Require(t.num_labels == LPE_LABEL_NUM, "label classes were not emitted");
    const auto tag = [&](const char *name)
    {
      auto it = std::find(t.tags.begin(), t.tags.end(), ustring(name));
      Require(it != t.tags.end(), "tag missing");
      return int(it - t.tags.begin()) + 1;
    };
    const uint wall = Step(t, t.start, LPE_EVENT_RD, tag("wall"));
    const uint glossy = Step(t, wall, LPE_EVENT_RG);
    Require(Accepts(t, Step(t, glossy, LPE_EVENT_L, tag("key light")), 0), "sequence did not match");
    Require(Accepts(t, Step(t, Step(t, glossy, LPE_EVENT_RG), LPE_EVENT_L, tag("key light")), 0),
            "repetition did not match");
    Require(!Accepts(t, Step(t, wall, LPE_EVENT_L, tag("key light")), 0), "sequence collapsed to tag mapping");
    Require(!Accepts(t, Step(t, glossy, LPE_EVENT_L), 0), "untagged light matched tagged expression");
    Require(!Accepts(t, Step(t, Step(t, t.start, LPE_EVENT_RD), LPE_EVENT_L, tag("key light")), 0),
            "untagged object matched tagged expression");
    Require(Accepts(t, Step(t, Step(t, t.start, LPE_EVENT_RG, 0, LPE_LABEL_COAT), LPE_EVENT_L), 6),
            "coat label missing");
    Require(!Accepts(t, Step(t, Step(t, t.start, LPE_EVENT_RG), LPE_EVENT_L), 6), "plain glossy matched coat");
    Require(Accepts(t, Step(t, Step(t, t.start, LPE_EVENT_TD, 0, LPE_LABEL_SSS), LPE_EVENT_L), 9),
            "sss label missing");
    const uint lit = Step(t, Step(t, t.start, LPE_EVENT_RD), LPE_EVENT_L);
    Require(Accepts(t, lit, 12, LPE_RULE_UNOCCLUDED), "unoccluded rule missing");
    Require(!Accepts(t, lit, 12), "unoccluded rule used ordinary contribution");
    Require(Accepts(t, lit, 15, LPE_RULE_HOLDOUT), "holdout rule missing");
    Require(Accepts(t, t.start, 18, LPE_RULE_HOLDOUT_COVERAGE), "holdout coverage missing");
    Require(Accepts(t, Step(t, t.start, LPE_EVENT_L), 24), "visible light missing");
    Require(!Accepts(t, Step(t, t.start, LPE_EVENT_O), 24), "CL aliases emission");
    Require(Accepts(t, Step(t, t.start, LPE_EVENT_O), 27), "emission missing");
    Require(Accepts(t, Step(t, t.start, LPE_EVENT_B), 21), "complement's underlying expression missing");
    const auto read = lpe_read("holdouts;shadow;! C <RD> L");
    Require(read.type == PASS_LPE && read.holdout && read.negated &&
            read.lpe == "holdouts;!C<RD>L" && read.unoccluded == "holdouts;unoccluded;!C<RD>L",
            "authored prefixes were read incorrectly");
    Require(lpe_read("CL").type == PASS_VISIBLE_LIGHTS, "CL optimized incorrectly");
    Require(lpe_read("CO").type == PASS_EMISSION, "CO optimized incorrectly");
    const auto invalid = lpe_errors({"C(", "unknown;CDL", "C()L", "C.{0}L", "CDL"});
    Require(invalid.size() == 5 && !invalid[0].empty() && !invalid[1].empty() &&
            !invalid[2].empty() && !invalid[3].empty() && invalid[4].empty(), "errors were suppressed");
    std::cout << "LPE compiler event, tag, label, prefix, complement and rejection contracts passed\n";
    return 0;
  }
  catch (const std::exception &error)
  {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
