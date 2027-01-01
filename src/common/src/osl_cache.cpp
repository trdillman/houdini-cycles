// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/osl_cache.h"
#include "cycles_houdini/sha256.h"

#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <random>
#include <sstream>
#include <vector>

#ifdef _WIN32
#  define NOMINMAX
#  include <windows.h>
#endif

namespace cycles_houdini {
namespace {

namespace fs = std::filesystem;
using Argument = fs::path::string_type;

fs::path EnvPath(const char *name)
{
  const char *value = std::getenv(name);
  return value ? fs::path(value) : fs::path();
}

fs::path CacheDir()
{
  const fs::path override_dir = EnvPath("CYCLES_OSL_CACHE_DIR");
  if (!override_dir.empty()) {
    return override_dir;
  }
  fs::path parent = EnvPath("HOUDINI_TEMP_DIR");
  if (parent.empty()) {
    parent = fs::temp_directory_path();
  }
  return parent / "cycles_osl_cache";
}

fs::path FindCompiler()
{
#ifdef _WIN32
  const char *tool = "oslc.exe";
#else
  const char *tool = "oslc";
#endif
  const fs::path root = EnvPath("CYCLES_HOUDINI_ROOT");
  if (!root.empty()) {
    for (const fs::path &bin : {root / "bin", root / "runtime_stage" / "bin"}) {
      if (fs::is_regular_file(bin / tool)) {
        return fs::absolute(bin / tool);
      }
    }
  }
  const fs::path packages = EnvPath("HOUDINI_PACKAGE_DIR");
  if (!packages.empty()) {
    const fs::path compiler = packages / "cycles" / "runtime_stage" / "bin" / tool;
    if (fs::is_regular_file(compiler)) {
      return fs::absolute(compiler);
    }
  }
  return {};
}

bool NonemptyFile(const fs::path &path)
{
  std::error_code ec;
  return fs::is_regular_file(path, ec) && fs::file_size(path, ec) > 0 && !ec;
}

std::string ReadFile(const fs::path &path)
{
  std::ifstream file(path, std::ios::binary);
  std::ostringstream bytes;
  bytes << file.rdbuf();
  return bytes.str();
}

struct ScratchDir {
  fs::path path;

  explicit ScratchDir(const fs::path &parent)
  {
    std::random_device random;
    do {
      std::ostringstream name;
      name << ".compile-" << std::hex << random() << "-" << random();
      path = parent / name.str();
    } while (!fs::create_directory(path));
  }

  ~ScratchDir()
  {
    std::error_code ignored;
    fs::remove_all(path, ignored);
  }
};

#ifdef _WIN32
std::wstring QuoteArgument(const std::wstring &arg)
{
  std::wstring quoted = L"\"";
  size_t backslashes = 0;
  for (const wchar_t ch : arg) {
    if (ch == L'\\') {
      ++backslashes;
      continue;
    }
    quoted.append(ch == L'"' ? backslashes * 2 + 1 : backslashes, L'\\');
    quoted += ch;
    backslashes = 0;
  }
  quoted.append(backslashes * 2, L'\\');
  quoted += L'"';
  return quoted;
}

struct FileHandle {
  HANDLE value;

  explicit FileHandle(HANDLE handle) : value(handle) {}

  ~FileHandle()
  {
    if (value != INVALID_HANDLE_VALUE) {
      CloseHandle(value);
    }
  }
};

bool RunCompiler(const fs::path &compiler,
                 const std::vector<Argument> &args,
                 const fs::path &out,
                 const fs::path &err)
{
  std::wstring cmd = QuoteArgument(compiler.native());
  for (const Argument &arg : args) {
    cmd += L" " + QuoteArgument(arg);
  }

  SECURITY_ATTRIBUTES inheritable{sizeof(SECURITY_ATTRIBUTES), nullptr, TRUE};
  const FileHandle input(CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                    &inheritable, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr));
  const FileHandle output(CreateFileW(out.c_str(), GENERIC_WRITE, FILE_SHARE_READ, &inheritable,
                                     CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr));
  const FileHandle error(CreateFileW(err.c_str(), GENERIC_WRITE, FILE_SHARE_READ, &inheritable,
                                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr));
  if (input.value == INVALID_HANDLE_VALUE || output.value == INVALID_HANDLE_VALUE ||
      error.value == INVALID_HANDLE_VALUE) {
    return false;
  }

  // Concurrent compiler children inherit only their own redirected handles.
  SIZE_T bytes = 0;
  InitializeProcThreadAttributeList(nullptr, 1, 0, &bytes);
  std::vector<unsigned char> storage(bytes);
  auto *attributes = reinterpret_cast<PPROC_THREAD_ATTRIBUTE_LIST>(storage.data());
  if (!InitializeProcThreadAttributeList(attributes, 1, 0, &bytes)) {
    return false;
  }
  HANDLE handles[] = {input.value, output.value, error.value};
  STARTUPINFOEXW startup{};
  startup.StartupInfo.cb = sizeof(startup);
  startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
  startup.StartupInfo.hStdInput = input.value;
  startup.StartupInfo.hStdOutput = output.value;
  startup.StartupInfo.hStdError = error.value;
  startup.lpAttributeList = attributes;
  PROCESS_INFORMATION process{};
  const BOOL started = UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                                handles, sizeof(handles), nullptr, nullptr) &&
                       CreateProcessW(compiler.c_str(), cmd.data(), nullptr, nullptr, TRUE,
                                      EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW, nullptr,
                                      nullptr, &startup.StartupInfo, &process);
  DeleteProcThreadAttributeList(attributes);
  if (!started) {
    return false;
  }

  const FileHandle worker(process.hProcess);
  const FileHandle thread(process.hThread);
  if (WaitForSingleObject(worker.value, 30000) != WAIT_OBJECT_0) {
    TerminateProcess(worker.value, 1);
    WaitForSingleObject(worker.value, INFINITE);
    return false;
  }
  DWORD exit_code = 1;
  return GetExitCodeProcess(worker.value, &exit_code) && exit_code == 0;
}
#else
std::string QuoteArgument(const std::string &arg)
{
  std::string quoted = "'";
  for (const char ch : arg) {
    if (ch == '\'') {
      quoted += "'\\''";
    }
    else {
      quoted += ch;
    }
  }
  return quoted + "'";
}

bool RunCompiler(const fs::path &compiler,
                 const std::vector<Argument> &args,
                 const fs::path &out,
                 const fs::path &err)
{
  std::string cmd = QuoteArgument(compiler.native());
  for (const Argument &arg : args) {
    cmd += " " + QuoteArgument(arg);
  }
  cmd += " </dev/null >" + QuoteArgument(out.native()) + " 2>" + QuoteArgument(err.native());
  return std::system(cmd.c_str()) == 0;
}
#endif

std::string CacheKey(const fs::path &compiler, const fs::path &preprocessed)
{
  std::ostringstream identity;
  identity << "osl-cache-v3-sha256 -q -O2 -DSTDOSL_H\n" << compiler.generic_string() << "\n";
  for (const fs::path &path : {compiler, compiler.parent_path() / "oslcomp.dll",
                              compiler.parent_path() / "liboslcomp.so",
                              compiler.parent_path() / "liboslcomp.dylib"}) {
    if (fs::is_regular_file(path)) {
      identity << path.filename().generic_string() << ":" << Sha256(ReadFile(path)) << "\n";
    }
  }
  identity << ReadFile(preprocessed);

  return Sha256(identity.str());
}
}  // namespace

OslCompileResult CompileOslCached(const fs::path &source)
{
  OslCompileResult result;
  try {
    if (source.empty() || !fs::is_regular_file(source)) {
      result.error = "osl_source_not_found:" + source.string();
      return result;
    }
    const fs::path src = fs::canonical(source);
    if (src.extension() == ".oso") {
      const std::string bytes = ReadFile(src);
      if (bytes.rfind("OpenShadingLanguage ", 0) != 0) {
        result.error = "invalid_oso_header:" + src.string();
        return result;
      }
      const fs::path cache = fs::absolute(CacheDir());
      fs::create_directories(cache);
      const fs::path target = cache / (src.stem().string() + "_" + Sha256(bytes) + ".oso");
      if (!NonemptyFile(target)) {
        const ScratchDir scratch(cache);
        const fs::path snapshot = scratch.path / "shader.oso";
        std::ofstream(snapshot, std::ios::binary) << bytes;
        std::error_code ec;
        fs::rename(snapshot, target, ec);
        if (ec && !NonemptyFile(target)) {
          result.error = "osl_cache_rename_failed:" + ec.message();
          return result;
        }
      }
      result.oso_path = target;
      result.cache_hit = true;
      return result;
    }
    const fs::path compiler = FindCompiler();
    if (compiler.empty()) {
      result.error = "oslc_not_found";
      return result;
    }

    const fs::path cache = fs::absolute(CacheDir());
    fs::create_directories(cache);
    const ScratchDir scratch(cache);
    const fs::path preprocessed = scratch.path / "preprocessed.osl";
    const fs::path diagnostics = scratch.path / "diagnostics.log";
    const fs::path tmp_oso = scratch.path / "shader.oso";
    std::vector<Argument> args = {fs::path("-q").native(), fs::path("-O2").native(),
                                  fs::path("-I").native() + src.parent_path().native()};
    const fs::path headers = compiler.parent_path().parent_path() / "osl";
    if (fs::is_directory(headers)) {
      args.push_back(fs::path("-I").native() + headers.native());
    }
    const size_t option_count = args.size();
    args.insert(args.end(), {fs::path("-E").native(), src.native()});
    if (!RunCompiler(compiler, args, preprocessed, diagnostics) || !NonemptyFile(preprocessed)) {
      result.error = "oslc_preprocess_failed:" + ReadFile(diagnostics);
      return result;
    }

    fs::path filename = src.stem();
    filename += "_" + CacheKey(compiler, preprocessed) + ".oso";
    const fs::path oso_path = cache / filename;
    if (NonemptyFile(oso_path)) {
      result.cache_hit = true;
      result.oso_path = oso_path;
      return result;
    }

    result.attempted_compile = true;
    args.resize(option_count);
    // The compiler already expanded stdosl.h in the snapshot. Compile the
    // same bytes that were hashed even if an artist edits a header in flight.
    args.insert(args.end(), {fs::path("-DSTDOSL_H").native(), fs::path("-o").native(),
                             tmp_oso.native(), preprocessed.native()});
    if (!RunCompiler(compiler, args, scratch.path / "stdout.log", diagnostics) ||
        !NonemptyFile(tmp_oso)) {
      result.error = "oslc_compile_failed:" + ReadFile(diagnostics);
      return result;
    }

    if (!NonemptyFile(oso_path)) {
      std::error_code ec;
      fs::rename(tmp_oso, oso_path, ec);
      if (ec && !NonemptyFile(oso_path)) {
        result.error = "osl_cache_rename_failed:" + ec.message();
        return result;
      }
    }
    result.oso_path = oso_path;
  }
  catch (const std::exception &error) {
    result.error = error.what();
  }
  return result;
}

}  // namespace cycles_houdini
