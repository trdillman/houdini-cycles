/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "field.h"

#include "util/log.h"

#ifdef WITH_OPENVDB
#  include "hydra/session.h"
#  include "scene/image_vdb.h"
#  include "scene/scene.h"
#endif

#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/usd/sdf/assetPath.h>

#include <cstdlib>
#include <cstdio>

HDCYCLES_NAMESPACE_OPEN_SCOPE

#if PXR_VERSION < 2108
// clang-format off
TF_DEFINE_PRIVATE_TOKENS(_tokens,
   (fieldName)
);
// clang-format on
#endif

namespace {

bool VolumeDiagnosticsEnabled()
{
  const char *value = std::getenv("HDCYCLES_VOLUME_DIAGNOSTICS");
  return value && value[0] != '\0' && value[0] != '0';
}

}  // namespace

#ifdef WITH_OPENVDB
class HdCyclesVolumeLoader : public VDBImageLoader {
 public:
  HdCyclesVolumeLoader(const std::string &filePath, const std::string &gridName)
      : VDBImageLoader(gridName)
  {
    /* Disable delay loading and file copying, this has poor performance on network drives. */
    const bool delay_load = false;
    try {
      openvdb::io::File file(filePath);
#  ifdef OPENVDB_USE_DELAYED_LOADING
      file.setCopyMaxBytes(0);
#  endif
      if (file.open(delay_load)) {
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS openvdb_open file=%s grid=%s\n",
                       filePath.c_str(),
                       gridName.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS openvdb_open file=%s grid=%s",
                    filePath.c_str(),
                    gridName.c_str());
        }
        grid = file.readGrid(gridName);
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS openvdb_read file=%s grid=%s loaded=%s\n",
                       filePath.c_str(),
                       gridName.c_str(),
                       grid ? "true" : "false");
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS openvdb_read file=%s grid=%s loaded=%s",
                    filePath.c_str(),
                    gridName.c_str(),
                    grid ? "true" : "false");
        }
      }
      else if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS openvdb_open_failed file=%s grid=%s\n",
                     filePath.c_str(),
                     gridName.c_str());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS openvdb_open_failed file=%s grid=%s",
                  filePath.c_str(),
                  gridName.c_str());
      }
    }
    catch (const openvdb::IoError &e) {
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS openvdb_io_error file=%s grid=%s error=%s\n",
                     filePath.c_str(),
                     gridName.c_str(),
                     e.what());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS openvdb_io_error file=%s grid=%s error=%s",
                  filePath.c_str(),
                  gridName.c_str(),
                  e.what());
      }
      LOG_ERROR << "Error loading OpenVDB file: " << e.what();
    }
    catch (...) {
      if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS openvdb_unknown_error file=%s grid=%s\n",
                     filePath.c_str(),
                     gridName.c_str());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS openvdb_unknown_error file=%s grid=%s",
                  filePath.c_str(),
                  gridName.c_str());
      }
      LOG_ERROR << "Error loading OpenVDB file: Unknown error";
    }
  }
};
#endif

HdCyclesField::HdCyclesField(const SdfPath &bprimId, const TfToken & /*typeId*/) : HdField(bprimId)
{
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr, "HDCYCLES_VOLUME_DIAGNOSTICS field_constructed id=%s\n", GetId().GetText());
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS field_constructed id=%s", GetId().GetText());
  }
}

HdCyclesField::~HdCyclesField() = default;

HdDirtyBits HdCyclesField::GetInitialDirtyBitsMask() const
{
  return DirtyBits::DirtyParams;
}

void HdCyclesField::Sync(HdSceneDelegate *sceneDelegate,
                         HdRenderParam *renderParam,
                         HdDirtyBits *dirtyBits)
{
  if (VolumeDiagnosticsEnabled()) {
    std::fprintf(stderr,
                 "HDCYCLES_VOLUME_DIAGNOSTICS field_sync_enter field=%s dirtyBits=%u\n",
                 GetId().GetText(),
                 static_cast<unsigned int>(*dirtyBits));
    std::fflush(stderr);
    TF_WARN("HDCYCLES_VOLUME_DIAGNOSTICS field_sync_enter field=%s dirtyBits=%u",
            GetId().GetText(),
            static_cast<unsigned int>(*dirtyBits));
  }

#ifdef WITH_OPENVDB
  VtValue value;
  const SdfPath &id = GetId();

  if (*dirtyBits & DirtyBits::DirtyParams) {
    value = sceneDelegate->Get(id, HdFieldTokens->filePath);
    if (value.IsHolding<SdfAssetPath>()) {
      std::string filename = value.UncheckedGet<SdfAssetPath>().GetResolvedPath();
      if (filename.empty()) {
        filename = value.UncheckedGet<SdfAssetPath>().GetAssetPath();
      }
      if (VolumeDiagnosticsEnabled()) {
        const SdfAssetPath &assetPath = value.UncheckedGet<SdfAssetPath>();
        std::fprintf(stderr,
                     "HDCYCLES_VOLUME_DIAGNOSTICS field=%s filePath=%s resolvedPath=%s chosenFile=%s\n",
                     id.GetText(),
                     assetPath.GetAssetPath().c_str(),
                     assetPath.GetResolvedPath().c_str(),
                     filename.c_str());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS field=%s filePath=%s resolvedPath=%s chosenFile=%s",
                  id.GetText(),
                  assetPath.GetAssetPath().c_str(),
                  assetPath.GetResolvedPath().c_str(),
                  filename.c_str());
      }

#  if PXR_VERSION >= 2108
      value = sceneDelegate->Get(id, HdFieldTokens->fieldName);
#  else
      value = sceneDelegate->Get(id, _tokens->fieldName);
#  endif
      if (value.IsHolding<TfToken>()) {
        const std::string fieldName = value.UncheckedGet<TfToken>().GetString();
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS field=%s fieldName=%s\n",
                       id.GetText(),
                       fieldName.c_str());
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS field=%s fieldName=%s",
                    id.GetText(),
                    fieldName.c_str());
        }
        unique_ptr<ImageLoader> loader = make_unique<HdCyclesVolumeLoader>(
            filename, fieldName);

        const SceneLock lock(renderParam);

        ImageParams params;
        params.frame = 0.0f;

        _handle = lock.scene->image_manager->add_image(std::move(loader), params, false);
        if (VolumeDiagnosticsEnabled()) {
          std::fprintf(stderr,
                       "HDCYCLES_VOLUME_DIAGNOSTICS field=%s image_handle_empty=%s\n",
                       id.GetText(),
                       _handle.empty() ? "true" : "false");
          std::fflush(stderr);
          TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS field=%s image_handle_empty=%s",
                    id.GetText(),
                    _handle.empty() ? "true" : "false");
        }
      }
      else if (VolumeDiagnosticsEnabled()) {
        std::fprintf(stderr, "HDCYCLES_VOLUME_DIAGNOSTICS field=%s missing_fieldName\n", id.GetText());
        std::fflush(stderr);
        TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS field=%s missing_fieldName", id.GetText());
      }
    }
    else if (VolumeDiagnosticsEnabled()) {
      std::fprintf(stderr, "HDCYCLES_VOLUME_DIAGNOSTICS field=%s missing_filePath\n", id.GetText());
      std::fflush(stderr);
      TF_STATUS("HDCYCLES_VOLUME_DIAGNOSTICS field=%s missing_filePath", id.GetText());
    }
  }
#else
  (void)sceneDelegate;
  (void)renderParam;
#endif

  *dirtyBits = DirtyBits::Clean;
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
