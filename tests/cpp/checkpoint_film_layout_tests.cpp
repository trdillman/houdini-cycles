/* SPDX-License-Identifier: Apache-2.0 */
#include "checkpoint_film_layout.h"
#include "cycles_houdini/render_checkpoint.h"
#include <filesystem>
#include <iostream>
#include <stdexcept>

static void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

int main(int argc, char **argv)
{
  try {
    if (argc != 2) throw std::runtime_error("Expected checkpoint scratch path");
    ccl::BufferParams params;
    params.width = params.height = params.window_width = params.window_height = 1;
    params.full_width = params.full_height = 1;
    params.pass_stride = 4;
    ccl::BufferPass pass;
    pass.type = ccl::PASS_COMBINED;
    pass.offset = 0;
    params.passes.push_back(pass);
    // Actual OIIO empty ustring.c_str() is null. The production adapter must
    // quote owning strings for empty layer/view/name/lightgroup/LPE fields.
    const std::string empty_layout = CheckpointFilmLayout(params);
    Require(!empty_layout.empty(), "Empty native names did not serialize");
    cycles_houdini::RenderCheckpoint stored;
    stored.identity = "native-empty-names";
    stored.layout = empty_layout;
    stored.width = stored.height = 1;
    stored.pass_stride = 4;
    stored.rendered_samples = 1;
    stored.pixels = {0.25f, 0.5f, 0.75f, 1.0f};
    cycles_houdini::WriteRenderCheckpoint(argv[1], stored);
    const auto read = cycles_houdini::ReadRenderCheckpoint(argv[1], stored.identity, empty_layout, 1024);
    Require(read.pixels == stored.pixels, "Native adapter film roundtrip changed pixels");
    params.passes[0].lpe = ccl::ustring("C<RD>L");
    Require(CheckpointFilmLayout(params) != empty_layout, "LPE expression missing from layout identity");
    bool rejected = false;
    try { cycles_houdini::ReadRenderCheckpoint(argv[1], stored.identity, CheckpointFilmLayout(params), 1024); }
    catch (const cycles_houdini::CheckpointError &) { rejected = true; }
    Require(rejected, "Different LPE layout accepted a stale checkpoint");
    std::filesystem::remove(argv[1]);
    std::cout << "checkpoint_film_layout_tests: real empty native names and LPE identity passed\n";
    return 0;
  }
  catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
  }
}
