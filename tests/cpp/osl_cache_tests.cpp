// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/osl_cache.h"
#include "cycles_houdini/sha256.h"

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

namespace fs = std::filesystem;

void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

void TestSha256()
{
  using cycles_houdini::Sha256;
  Require(Sha256("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
          "SHA256 empty vector");
  Require(Sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
          "SHA256 short vector");
  Require(Sha256("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq") ==
          "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
          "SHA256 padded block vector");
  Require(Sha256(std::string(1000000, 'a')) ==
          "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
          "SHA256 million-byte vector");
}

void SetEnv(const char *name, const std::string &value)
{
#ifdef _WIN32
  _putenv_s(name, value.c_str());
#else
  setenv(name, value.c_str(), 1);
#endif
}

void Write(const fs::path &path, const std::string &value)
{
  std::ofstream(path, std::ios::binary) << value;
}

void TestRealCompilerCache(const fs::path &runtime_root)
{
  const fs::path root = fs::temp_directory_path() /
      ("cycles OSL cache test " + std::to_string(std::rand()));
  Require(!fs::exists(root), "scratch collision");
  fs::create_directories(root);
  struct Cleanup {
    fs::path path;
    ~Cleanup() { std::error_code ec; fs::remove_all(path, ec); }
  } cleanup{root};
  SetEnv("CYCLES_HOUDINI_ROOT", fs::absolute(runtime_root).string());
  SetEnv("CYCLES_OSL_CACHE_DIR", (root / "cache & results").string());
  const fs::path source = root / "material.osl";
  const fs::path header = root / "strength.h";
  Write(header, "#define STRENGTH 2.0\n");
  Write(source, "#include \"strength.h\"\nsurface material(output closure color BSDF = 0) "
                "{ BSDF = STRENGTH * emission(); }\n");
  const auto cold = cycles_houdini::CompileOslCached(source);
  Require(!cold.oso_path.empty(), cold.error.c_str());
  Require(cold.attempted_compile && !cold.cache_hit, "cold compile was not compiled");
  const auto warm = cycles_houdini::CompileOslCached(source);
  Require(warm.cache_hit && warm.oso_path == cold.oso_path, "identical shader did not hit cache");
  const auto header_time = fs::last_write_time(header);
  Write(header, "#define STRENGTH 9.0\n");
  fs::last_write_time(header, header_time);
  const auto edited = cycles_houdini::CompileOslCached(source);
  Require(!edited.oso_path.empty(), edited.error.c_str());
  Require(edited.attempted_compile && edited.oso_path != cold.oso_path,
          "header content edit reused stale shader");
  Require(edited.oso_path.stem().string().size() == std::string("material_").size() + 64,
          "cache key is not full SHA256");
  const auto precompiled = cycles_houdini::CompileOslCached(edited.oso_path);
  Require(!precompiled.oso_path.empty() && !precompiled.attempted_compile,
          "precompiled OSO was passed to oslc");
  const fs::path invalid_oso = root / "invalid.oso";
  Write(invalid_oso, "this is not OpenShadingLanguage bytecode");
  Require(cycles_houdini::CompileOslCached(invalid_oso).oso_path.empty(),
          "invalid OSO header was accepted");
  Write(source, "surface material( {{{ invalid\n");
  const auto invalid = cycles_houdini::CompileOslCached(source);
  Require(invalid.oso_path.empty() && !invalid.error.empty(), "invalid OSL silently reused cache");
  std::cout << "Real oslc cache cold/hit/header invalidation/error: PASS\n";
}

int main(int argc, char **argv)
{
  try {
    TestSha256();
    std::cout << "SHA256 published vectors: PASS\n";
    if (argc == 2) TestRealCompilerCache(argv[1]);
    else std::cout << "Real oslc cache: NOT RUN (pass staged runtime root as argument)\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
