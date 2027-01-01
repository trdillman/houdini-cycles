// SPDX-License-Identifier: Apache-2.0
#include "houdini_image.h"

#include <IMG/IMG_File.h>
#include <PXL/PXL_Raster.h>
#include <UT/UT_Array.h>
#include <UT/UT_UniquePtr.h>

#include <cmath>
#include <filesystem>
#include <iostream>
#include <stdexcept>

namespace fs = std::filesystem;

void Require(bool value, const char *message)
{
  if (!value) throw std::runtime_error(message);
}

void WriteRat(const fs::path &path, float red)
{
  PXL_Raster raster(PACK_RGBA, PXL_FLOAT32, 4, 4);
  auto *pixels = static_cast<float *>(raster.getPixels());
  for (int i = 0; i < 16; ++i) {
    pixels[4 * i] = red + float(i) / 16.0f;
    pixels[4 * i + 1] = 0.25f;
    pixels[4 * i + 2] = 2.0f;
    pixels[4 * i + 3] = 0.5f;
  }
  Require(IMG_File::writeImage(path.string().c_str(), raster), "write real RAT fixture");
}

void Compare(const fs::path &source, const fs::path &converted)
{
  auto a = IMG_File::open(source.string().c_str());
  auto b = IMG_File::open(converted.string().c_str());
  Require(a && b, "open RAT and decoded image");
  UT_Array<UT_UniquePtr<PXL_Raster>> ar, br;
  Require(a->readImages(ar) && b->readImages(br), "read RAT and decoded image");
  Require(ar.size() == br.size() && ar.size() > 0, "RAT plane count preserved");
  for (exint plane = 0; plane < ar.size(); ++plane) {
    Require(ar[plane]->getXres() == br[plane]->getXres() &&
            ar[plane]->getYres() == br[plane]->getYres(), "RAT dimensions preserved");
    Require(ar[plane]->getNumChannels() == br[plane]->getNumChannels(), "RAT channels preserved");
    for (exint y = 0; y < ar[plane]->getYres(); ++y) {
      for (exint x = 0; x < ar[plane]->getXres(); ++x) {
        float av[4] = {}, bv[4] = {};
        ar[plane]->getPixelValue(x, y, av);
        br[plane]->getPixelValue(x, y, bv);
        for (int c = 0; c < 4; ++c) {
          Require(std::abs(av[c] - bv[c]) < 1.0e-6f, "RAT HDR/alpha pixels preserved");
        }
      }
    }
  }
}

int main(int argc, char **argv)
{
  try {
    const fs::path directory = argc > 1 ? fs::path(argv[1]) :
        fs::temp_directory_path() / "hdcycles-rat-native-test";
    fs::create_directories(directory);
    const fs::path rat = directory / "HDR.RAT";
    WriteRat(rat, 4.123456f);
    const std::string first = HdCycles::ResolveHoudiniRatImage(rat.string());
    Require(first != rat.string(), "RAT uses decoded image");
    Compare(rat, first);
    Require(HdCycles::ResolveHoudiniRatImage(rat.string()) == first, "unchanged RAT cache hit");
    WriteRat(rat, 8.0f);
    const auto second = HdCycles::ResolveHoudiniRatImage(rat.string());
    Require(first != second, "changed RAT invalidates cache");
    Compare(rat, second);
    WriteRat(directory / "tiles.1001.rat", 2.0f);
    WriteRat(directory / "tiles.1002.rat", 16.0f);
    const auto pattern = HdCycles::ResolveHoudiniRatImage((directory / "tiles.<udim>.rat").string());
    for (const auto *tile : {"1001", "1002"}) {
      auto resolved = pattern;
      resolved.replace(resolved.find("<UDIM>"), 6, tile);
      Compare(directory / (std::string("tiles.") + tile + ".rat"), resolved);
    }
    WriteRat(directory / "uvtiles.u1_v1.rat", 3.0f);
    WriteRat(directory / "uvtiles.u2_v3.rat", 18.0f);
    WriteRat(directory / "uvtiles.u10_v2.rat", 19.0f);
    WriteRat(directory / "uvtiles.u9_v900.rat", 21.0f);
    const auto uvpattern = HdCycles::ResolveHoudiniRatImage((directory / "uvtiles.<UVTILE>.rat").string());
    Require(uvpattern.find("<UDIM>") != std::string::npos, "UVTILE materializes as canonical UDIM cache pattern");
    for (const auto &tile : {std::pair{"u1_v1", "1001"}, {"u2_v3", "1022"}, {"u10_v2", "1020"}, {"u9_v900", "9999"}}) {
      auto resolved = uvpattern;
      resolved.replace(resolved.find("<UDIM>"), 6, tile.second);
      Compare(directory / (std::string("uvtiles.") + tile.first + ".rat"), resolved);
    }
    Require(HdCycles::ResolveHoudiniRatImage((directory / "uvtiles.<uvtile>.rat").string()) == uvpattern,
            "UVTILE token case does not relabel tiles");
    WriteRat(directory / "uvtiles.u2_v3.rat", 32.0f);
    const auto uvchanged = HdCycles::ResolveHoudiniRatImage((directory / "uvtiles.<UVTILE>.rat").string());
    Require(uvchanged != uvpattern, "changing any UVTILE invalidates the combined cache key");
    auto changedTile = uvchanged;
    changedTile.replace(changedTile.find("<UDIM>"), 6, "1022");
    Compare(directory / "uvtiles.u2_v3.rat", changedTile);
    WriteRat(directory / "uvtiles.u10_v900.rat", 3.0f);
    Require(HdCycles::ResolveHoudiniRatImage((directory / "uvtiles.<UVTILE>.rat").string()) == uvchanged,
            "UVTILE outside the four-digit UDIM range cannot alias a valid tile");
    WriteRat(directory / "uvtiles.u01_v1.rat", 3.0f);
    bool duplicateRejected = false;
    try { HdCycles::ResolveHoudiniRatImage((directory / "uvtiles.<UVTILE>.rat").string()); }
    catch (const std::runtime_error &) { duplicateRejected = true; }
    Require(duplicateRejected, "UVTILE aliases cannot silently overwrite the same cached ID");
    fs::remove(directory / "uvtiles.u01_v1.rat");
    Require(HdCycles::ResolveHoudiniRatImage("op:/img/live/OUT") == "op:/img/live/OUT",
            "COP remains owned by live resolver");
    Require(HdCycles::ResolveHoudiniRatImage("tiles.<UDIM>.exr") == "tiles.<UDIM>.exr",
            "ordinary UDIM unchanged");
    bool rejected = false;
    try { HdCycles::ResolveHoudiniRatImage((directory / "missing.rat").string()); }
    catch (const std::runtime_error &) { rejected = true; }
    Require(rejected, "missing RAT rejected explicitly");
    std::cout << "houdini_rat_image_tests: real RAT HDR/alpha, reload, UDIM and UVTILE pixels passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
