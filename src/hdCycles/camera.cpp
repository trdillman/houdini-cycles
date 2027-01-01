/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "cycles_bridge/interactive_policy.h"
#include "camera.h"
#include "session.h"
#include "volume.h"
#include "scene/camera.h"
#include "scene/integrator.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "session/session.h"

#include <pxr/base/gf/frustum.h>
#include <pxr/imaging/hd/sceneDelegate.h>
#include <pxr/usd/usdGeom/tokens.h>

#include <algorithm>

HDCYCLES_NAMESPACE_OPEN_SCOPE

extern Transform convert_transform(const GfMatrix4d &matrix);
static Transform convert_camera_transform(const GfMatrix4d &matrix,
                                          const float metersPerUnit,
                                          const bool equisolid = false)
{
  Transform t = convert_transform(matrix);
  // Flip Z axis
  t.x.z *= -1.0f;
  t.y.z *= -1.0f;
  t.z.z *= -1.0f;
  // Scale translation
  t.x.w *= metersPerUnit;
  t.y.w *= metersPerUnit;
  t.z.w *= metersPerUnit;
  if (equisolid) {
    // Map panorama forward (+X), right (-Y), and up (+Z) to camera space.
    t = t * make_transform(0, -1, 0, 0,
                           0, 0, 1, 0,
                           1, 0, 0, 0);
  }
  return t;
}

static void mark_volume_fields_dirty(HdSceneDelegate *sceneDelegate)
{
  HdRenderIndex &renderIndex = sceneDelegate->GetRenderIndex();
  HdChangeTracker &changeTracker = renderIndex.GetChangeTracker();
  for (const SdfPath &rprimId : renderIndex.GetRprimIds()) {
    if (dynamic_cast<const HdCyclesVolume *>(renderIndex.GetRprim(rprimId)) != nullptr) {
      changeTracker.MarkRprimDirty(rprimId, HdChangeTracker::DirtyVolumeField);
    }
  }
}

static std::string camera_param_string(const VtValue &value, const std::string &fallback)
{
  if (value.IsHolding<TfToken>()) {
    return value.UncheckedGet<TfToken>().GetString();
  }
  if (value.IsHolding<std::string>()) {
    return value.UncheckedGet<std::string>();
  }
  return fallback;
}

#if PXR_VERSION < 2102
// clang-format off
TF_DEFINE_PRIVATE_TOKENS(_tokens,
    (projection)
    (orthographic)
);
// clang-format on
#endif

HdCyclesCamera::HdCyclesCamera(const SdfPath &sprimId) : HdCamera(sprimId)
{
#if PXR_VERSION >= 2102
  // Synchronize default values
  _horizontalAperture = _data.GetHorizontalAperture() * GfCamera::APERTURE_UNIT;
  _verticalAperture = _data.GetVerticalAperture() * GfCamera::APERTURE_UNIT;
  _horizontalApertureOffset = _data.GetHorizontalApertureOffset() * GfCamera::APERTURE_UNIT;
  _verticalApertureOffset = _data.GetVerticalApertureOffset() * GfCamera::APERTURE_UNIT;
  _focalLength = _data.GetFocalLength() * GfCamera::FOCAL_LENGTH_UNIT;
  _clippingRange = _data.GetClippingRange();
  _fStop = _data.GetFStop();
  _focusDistance = _data.GetFocusDistance();
#endif
}

HdCyclesCamera::~HdCyclesCamera() = default;

HdDirtyBits HdCyclesCamera::GetInitialDirtyBitsMask() const
{
  return DirtyBits::AllDirty;
}

void HdCyclesCamera::Sync(HdSceneDelegate *sceneDelegate,
                          HdRenderParam *renderParam,
                          HdDirtyBits *dirtyBits)
{
  if (*dirtyBits == DirtyBits::Clean) {
    return;
  }

  VtValue value;
  const SdfPath &id = GetId();

  if (*dirtyBits & DirtyBits::DirtyParams) {
    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->shutterOpen);
    if (!value.IsEmpty()) {
      _shutterOpen = value.Get<double>();
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->shutterClose);
    if (!value.IsEmpty()) {
      _shutterClose = value.Get<double>();
    }
  }

#if PXR_VERSION >= 2102
  if (*dirtyBits & (DirtyBits::DirtyTransform | DirtyBits::DirtyParams)) {
    if (_shutterClose > _shutterOpen) {
      sceneDelegate->SampleTransform(
          id,
          static_cast<float>(_shutterOpen),
          static_cast<float>(_shutterClose),
          &_transformSamples);
    }
    else {
      sceneDelegate->SampleTransform(id, &_transformSamples);
    }

    if (_transformSamples.count > 0) {
      _transform = _transformSamples.Resample(0.0f);
      _data.SetTransform(_transform);
    }
  }
#else
  if (*dirtyBits & DirtyBits::DirtyViewMatrix) {
    sceneDelegate->SampleTransform(id, &_transformSamples);

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->worldToViewMatrix);
    if (!value.IsEmpty()) {
      _worldToViewMatrix = value.Get<GfMatrix4d>();
      _worldToViewInverseMatrix = _worldToViewMatrix.GetInverse();
      _data.SetTransform(_worldToViewInverseMatrix);
    }
  }
#endif

#if PXR_VERSION < 2111
  if (*dirtyBits & DirtyBits::DirtyProjMatrix) {
    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->projectionMatrix);
    if (!value.IsEmpty()) {
      _projectionMatrix = value.Get<GfMatrix4d>();
      const float focalLength = _data.GetFocalLength();  // Get default focal length
#  if PXR_VERSION >= 2102
      _data.SetFromViewAndProjectionMatrix(GetViewMatrix(), _projectionMatrix, focalLength);
#  else
      if (_projectionMatrix[2][3] < -0.5) {
        _data.SetProjection(GfCamera::Perspective);

        const float horizontalAperture = (2.0 * focalLength) / _projectionMatrix[0][0];
        _data.SetHorizontalAperture(horizontalAperture);
        _data.SetHorizontalApertureOffset(0.5 * horizontalAperture * _projectionMatrix[2][0]);
        const float verticalAperture = (2.0 * focalLength) / _projectionMatrix[1][1];
        _data.SetVerticalAperture(verticalAperture);
        _data.SetVerticalApertureOffset(0.5 * verticalAperture * _projectionMatrix[2][1]);

        _data.SetClippingRange(
            GfRange1f(_projectionMatrix[3][2] / (_projectionMatrix[2][2] - 1.0),
                      _projectionMatrix[3][2] / (_projectionMatrix[2][2] + 1.0)));
      }
      else {
        _data.SetProjection(GfCamera::Orthographic);

        const float horizontalAperture = (2.0 / GfCamera::APERTURE_UNIT) / _projectionMatrix[0][0];
        _data.SetHorizontalAperture(horizontalAperture);
        _data.SetHorizontalApertureOffset(-0.5 * horizontalAperture * _projectionMatrix[3][0]);
        const float verticalAperture = (2.0 / GfCamera::APERTURE_UNIT) / _projectionMatrix[1][1];
        _data.SetVerticalAperture(verticalAperture);
        _data.SetVerticalApertureOffset(-0.5 * verticalAperture * _projectionMatrix[3][1]);

        const double nearMinusFarHalf = 1.0 / _projectionMatrix[2][2];
        const double nearPlusFarHalf = nearMinusFarHalf * _projectionMatrix[3][2];
        _data.SetClippingRange(
            GfRange1f(nearPlusFarHalf + nearMinusFarHalf, nearPlusFarHalf - nearMinusFarHalf));
      }
#  endif
    }
  }
#endif

  if (*dirtyBits & DirtyBits::DirtyWindowPolicy) {
    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->windowPolicy);
    if (!value.IsEmpty()) {
      _windowPolicy = value.Get<CameraUtilConformWindowPolicy>();
    }
  }

  if (*dirtyBits & DirtyBits::DirtyClipPlanes) {
    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->clipPlanes);
    if (!value.IsEmpty()) {
      _clipPlanes = value.Get<std::vector<GfVec4d>>();
    }
  }

  if (*dirtyBits & DirtyBits::DirtyParams) {
#if PXR_VERSION >= 2102
    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->projection);
    if (!value.IsEmpty()) {
      _projection = value.Get<Projection>();
      _data.SetProjection(_projection != Orthographic ? GfCamera::Perspective :
                                                        GfCamera::Orthographic);
    }
#else
    value = sceneDelegate->GetCameraParamValue(id, _tokens->projection);
    if (!value.IsEmpty()) {
      _data.SetProjection(value.Get<TfToken>() != _tokens->orthographic ? GfCamera::Perspective :
                                                                          GfCamera::Orthographic);
    }
#endif

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->horizontalAperture);
    if (!value.IsEmpty()) {
      const auto horizontalAperture = value.Get<float>();
#if PXR_VERSION >= 2102
      _horizontalAperture = horizontalAperture;
#endif
      _data.SetHorizontalAperture(horizontalAperture / GfCamera::APERTURE_UNIT);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->verticalAperture);
    if (!value.IsEmpty()) {
      const auto verticalAperture = value.Get<float>();
#if PXR_VERSION >= 2102
      _verticalAperture = verticalAperture;
#endif
      _data.SetVerticalAperture(verticalAperture / GfCamera::APERTURE_UNIT);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->horizontalApertureOffset);
    if (!value.IsEmpty()) {
      const auto horizontalApertureOffset = value.Get<float>();
#if PXR_VERSION >= 2102
      _horizontalApertureOffset = horizontalApertureOffset;
#endif
      _data.SetHorizontalApertureOffset(horizontalApertureOffset / GfCamera::APERTURE_UNIT);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->verticalApertureOffset);
    if (!value.IsEmpty()) {
      const auto verticalApertureOffset = value.Get<float>();
#if PXR_VERSION >= 2102
      _verticalApertureOffset = verticalApertureOffset;
#endif
      _data.SetVerticalApertureOffset(verticalApertureOffset / GfCamera::APERTURE_UNIT);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->focalLength);
    if (!value.IsEmpty()) {
      const auto focalLength = value.Get<float>();
#if PXR_VERSION >= 2102
      _focalLength = focalLength;
#endif
      _data.SetFocalLength(focalLength / GfCamera::FOCAL_LENGTH_UNIT);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->clippingRange);
    if (!value.IsEmpty()) {
      const auto clippingRange = value.Get<GfRange1f>();
#if PXR_VERSION >= 2102
      _clippingRange = clippingRange;
#endif
      _data.SetClippingRange(clippingRange);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->fStop);
    if (!value.IsEmpty()) {
      const auto fStop = value.Get<float>();
#if PXR_VERSION >= 2102
      _fStop = fStop;
#endif
      _data.SetFStop(fStop);
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->focusDistance);
    if (!value.IsEmpty()) {
      const auto focusDistance = value.Get<float>();
#if PXR_VERSION >= 2102
      _focusDistance = focusDistance;
#endif
      _data.SetFocusDistance(focusDistance);
    }

    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:type"));
    _cyclesCameraType = camera_param_string(value, "standard");
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:panorama_type"));
    _cyclesPanoramaType = camera_param_string(value, "equirectangular");
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:fisheye_fov"));
    _cyclesFisheyeFov = value.IsHolding<float>() ? value.UncheckedGet<float>() : 180.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:fisheye_lens"));
    _cyclesFisheyeLensMm = value.IsHolding<float>() ? value.UncheckedGet<float>() : 10.5f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:fisheye_sensor_width"));
    _cyclesFisheyeSensorWidthMm = value.IsHolding<float>() ? value.UncheckedGet<float>() : 32.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:latitude_min"));
    _cyclesLatitudeMin = value.IsHolding<float>() ? value.UncheckedGet<float>() : -90.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:latitude_max"));
    _cyclesLatitudeMax = value.IsHolding<float>() ? value.UncheckedGet<float>() : 90.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:longitude_min"));
    _cyclesLongitudeMin = value.IsHolding<float>() ? value.UncheckedGet<float>() : -180.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:longitude_max"));
    _cyclesLongitudeMax = value.IsHolding<float>() ? value.UncheckedGet<float>() : 180.0f;
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:rolling_shutter_type"));
    _cyclesRollingShutterType = camera_param_string(value, "none");
    value = sceneDelegate->GetCameraParamValue(id, TfToken("cycles:camera:rolling_shutter_duration"));
    _cyclesRollingShutterDuration = value.IsHolding<float>() ? value.UncheckedGet<float>() : 0.0f;

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->shutterOpen);
    if (!value.IsEmpty()) {
      _shutterOpen = value.Get<double>();
    }

    value = sceneDelegate->GetCameraParamValue(id, HdCameraTokens->shutterClose);
    if (!value.IsEmpty()) {
      _shutterClose = value.Get<double>();
    }

    /*
     * Volume rprims can sync before the render pass applies camera settings.
     * Establish motion demand during camera sync and resync only volumes when
     * the demand changes, preserving the normal static-scene attribute gate.
     */
    const SceneLock lock(renderParam);
    Scene *const scene = lock.scene;
    const bool motionWasNeeded = scene->need_motion() != Scene::MOTION_NONE;
    const float shutterTime = _shutterClose > _shutterOpen ?
                                  static_cast<float>(_shutterClose - _shutterOpen) :
                                  0.0f;
    scene->camera->set_shuttertime(shutterTime);
    const bool motionPassRequested = Pass::contains(scene->passes, PASS_MOTION);
    scene->integrator->set_motion_blur(shutterTime > 0.0f && !motionPassRequested);
    const bool motionIsNeeded = scene->need_motion() != Scene::MOTION_NONE;
    if (motionWasNeeded != motionIsNeeded) {
      mark_volume_fields_dirty(sceneDelegate);
    }
  }

  // Deep products may use a camera that is not the active beauty camera.
  // Their completion cache must be invalidated by camera-only edits too.
  static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  *dirtyBits = DirtyBits::Clean;
}

void HdCyclesCamera::Finalize(HdRenderParam *renderParam)
{
  static_cast<HdCyclesSession *>(renderParam)->TagSceneContentChanged();
  HdCamera::Finalize(renderParam);
}

void HdCyclesCamera::ApplyCameraSettings(HdRenderParam *renderParam, Camera *cam) const
{
  ApplyCameraSettings(renderParam, cam, std::nullopt, 1.0f);
}

void HdCyclesCamera::ApplyCameraSettings(HdRenderParam *renderParam, Camera *cam,
    const std::optional<CameraUtilConformWindowPolicy> &policy, const float pixelAspectRatio) const
{
  ApplyCameraSettings(renderParam, _data, policy.value_or(_windowPolicy), cam, pixelAspectRatio);

  auto *const renderSession = static_cast<HdCyclesSession *>(renderParam);
  const float metersPerUnit = renderSession->GetStageMetersPerUnit();
  const float shutterTime = _shutterClose > _shutterOpen ?
                                static_cast<float>(_shutterClose - _shutterOpen) :
                                0.0f;

  cam->set_shuttertime(shutterTime);
  Scene *const scene = renderSession->session->scene.get();
  const bool motionPassRequested = Pass::contains(scene->passes, PASS_MOTION);
  scene->integrator->set_motion_blur(shutterTime > 0.0f && !motionPassRequested);

  bool equisolid = false;
  if (_cyclesCameraType == "panorama" || _cyclesCameraType == "panoramic") {
    cam->set_camera_type(CAMERA_PANORAMA);
    PanoramaType panoramaType = PANORAMA_EQUIRECTANGULAR;
    if (_cyclesPanoramaType == "fisheye_equidistant") {
      panoramaType = PANORAMA_FISHEYE_EQUIDISTANT;
    }
    else if (_cyclesPanoramaType == "fisheye_equisolid") {
      panoramaType = PANORAMA_FISHEYE_EQUISOLID;
      equisolid = true;
    }
    else if (_cyclesPanoramaType == "fisheye_lens_polynomial") {
      panoramaType = PANORAMA_FISHEYE_LENS_POLYNOMIAL;
    }
    else if (_cyclesPanoramaType == "mirrorball") {
      panoramaType = PANORAMA_MIRRORBALL;
    }
    cam->set_panorama_type(panoramaType);
    cam->set_fisheye_fov(GfDegreesToRadians(std::clamp(_cyclesFisheyeFov, 1.0f, 360.0f)));
    cam->set_fisheye_lens(std::max(0.01f, _cyclesFisheyeLensMm));
    const float sensorWidthMm = std::max(0.01f, _cyclesFisheyeSensorWidthMm);
    if (equisolid) {
      // Equisolid projects normalized raster coordinates onto a sensor in lens units.
      cam->set_viewplane_left(0.0f);
      cam->set_viewplane_right(1.0f);
      cam->set_viewplane_bottom(0.0f);
      cam->set_viewplane_top(1.0f);
      cam->set_sensorwidth(sensorWidthMm);
      cam->set_sensorheight(sensorWidthMm * static_cast<float>(cam->get_full_height()) /
                            std::max(1, cam->get_full_width()));
      cam->set_matrix(convert_camera_transform(_data.GetTransform(), metersPerUnit, equisolid));
    }
    else {
      cam->set_sensorwidth(sensorWidthMm * GfCamera::APERTURE_UNIT * metersPerUnit);
    }
    cam->set_latitude_min(GfDegreesToRadians(_cyclesLatitudeMin));
    cam->set_latitude_max(GfDegreesToRadians(_cyclesLatitudeMax));
    cam->set_longitude_min(GfDegreesToRadians(_cyclesLongitudeMin));
    cam->set_longitude_max(GfDegreesToRadians(_cyclesLongitudeMax));
  }
  else if (_cyclesCameraType == "orthographic") {
    cam->set_camera_type(CAMERA_ORTHOGRAPHIC);
  }

  if (_cyclesRollingShutterType == "top" && _cyclesRollingShutterDuration > 0.0f) {
    cam->set_rolling_shutter_type(Camera::ROLLING_SHUTTER_TOP);
    cam->set_rolling_shutter_duration(std::clamp(_cyclesRollingShutterDuration, 0.0f, 1.0f));
  }
  else {
    cam->set_rolling_shutter_type(Camera::ROLLING_SHUTTER_NONE);
    cam->set_rolling_shutter_duration(0.0f);
  }

  array<Transform> motion;
  if (_shutterClose > _shutterOpen && _transformSamples.count > 1) {
    const float t0 = static_cast<float>(_shutterOpen);
    const float t2 = static_cast<float>(_shutterClose);
    const float t1 = 0.5f * (t0 + t2);
    motion.resize(3);
    motion[0] = convert_camera_transform(_transformSamples.Resample(t0), metersPerUnit, equisolid);
    motion[1] = convert_camera_transform(_transformSamples.Resample(t1), metersPerUnit, equisolid);
    motion[2] = convert_camera_transform(_transformSamples.Resample(t2), metersPerUnit, equisolid);
  }
  else {
    motion.resize(_transformSamples.count);
    for (size_t i = 0; i < _transformSamples.count; ++i) {
      motion[i] = convert_camera_transform(_transformSamples.values[i], metersPerUnit, equisolid);
    }
  }
  cam->set_motion(motion);
  if (std::getenv("HDCYCLES_CAMERA_DIAG") != nullptr) {
    std::fprintf(stderr,
                 "HDCYCLES_CAMERA_DIAG id=%s shutterOpen=%g shutterClose=%g shutterTime=%g transformSamples=%zu metersPerUnit=%g\n",
                 GetId().GetText(),
                 _shutterOpen,
                 _shutterClose,
                 shutterTime,
                 _transformSamples.count,
                 metersPerUnit);
    std::fflush(stderr);
  }
}


void HdCyclesCamera::ApplyCameraSettings(HdRenderParam *renderParam,
                                         const GfCamera &dataUnconformedWindow,
                                         CameraUtilConformWindowPolicy windowPolicy,
                                         Camera *cam)
{
  ApplyCameraSettings(renderParam, dataUnconformedWindow, windowPolicy, cam, 1.0f);
}

void HdCyclesCamera::ApplyCameraSettings(HdRenderParam *renderParam,
                                         const GfCamera &dataUnconformedWindow,
                                         CameraUtilConformWindowPolicy windowPolicy,
                                         Camera *cam, const float pixelAspectRatio)
{
  const float width = cam->get_full_width();
  const float height = cam->get_full_height();

  auto data = dataUnconformedWindow;
  CameraUtilConformWindow(&data, windowPolicy, width * pixelAspectRatio / height);

  if (data.GetProjection() == GfCamera::Orthographic) {
    cam->set_camera_type(CAMERA_ORTHOGRAPHIC);
  }
  else {
    cam->set_camera_type(CAMERA_PERSPECTIVE);
  }

  const float metersPerUnit = static_cast<HdCyclesSession *>(renderParam)->GetStageMetersPerUnit();

  auto viewplane = data.GetFrustum().GetWindow();
  auto focalLength = 1.0f;
  if (data.GetProjection() == GfCamera::Perspective) {
    viewplane *= 2.0 / viewplane.GetSize()[1];  // Normalize viewplane
    focalLength = data.GetFocalLength() * GfCamera::FOCAL_LENGTH_UNIT * metersPerUnit;

    cam->set_fov(GfDegreesToRadians(data.GetFieldOfView(GfCamera::FOVVertical)));
  }

  cam->set_sensorwidth(data.GetHorizontalAperture() * GfCamera::APERTURE_UNIT * metersPerUnit);
  cam->set_sensorheight(data.GetVerticalAperture() * GfCamera::APERTURE_UNIT * metersPerUnit);

  cam->set_nearclip(data.GetClippingRange().GetMin() * metersPerUnit);
  cam->set_farclip(data.GetClippingRange().GetMax() * metersPerUnit);

  cam->set_viewplane_left(viewplane.GetMin()[0]);
  cam->set_viewplane_right(viewplane.GetMax()[0]);
  cam->set_viewplane_bottom(viewplane.GetMin()[1]);
  cam->set_viewplane_top(viewplane.GetMax()[1]);

  houdini_cycles::bridge::set_lens_aperture(*cam, focalLength, data.GetFStop());
  if (data.GetFStop() > 0.0f) {
    cam->set_focaldistance(data.GetFocusDistance() * metersPerUnit);
  }

  cam->set_matrix(convert_camera_transform(data.GetTransform(), metersPerUnit));
}

void HdCyclesCamera::ApplyCameraSettings(HdRenderParam *renderParam,
                                         const GfMatrix4d &worldToViewMatrix,
                                         const GfMatrix4d &projectionMatrix,
                                         const std::vector<GfVec4d> & /*clipPlanes*/,
                                         Camera *cam)
{
#if PXR_VERSION >= 2102
  GfCamera data;
  data.SetFromViewAndProjectionMatrix(worldToViewMatrix, projectionMatrix);

  ApplyCameraSettings(renderParam, data, CameraUtilFit, cam);
#else
  TF_CODING_ERROR("Not implemented");
#endif
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
