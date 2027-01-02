/* SPDX-License-Identifier: Apache-2.0 */
#include "../../src/hdCycles/deep_samples.h"
#include <array>
#include <iostream>
#include <stdexcept>

namespace {
using HdCycles::DeepSample;
using Passes = std::vector<std::vector<float>>;

void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
void Near(float actual, float expected, const char *message)
{
  Require(std::abs(actual - expected) < 2e-5f, message);
}
float Key(uint32_t bits)
{
  float result;
  std::memcpy(&result, &bits, sizeof(result));
  return result;
}
// Encode the native Cryptomatte accessor contract (only Y/W are already averaged).
void Slot(Passes &passes, size_t slot, size_t pixel, uint32_t key, float coverage,
          float weight, float z, float back, std::array<float, 3> rgb, float samples, float id=0)
{
  float *a=passes[slot*2].data()+pixel*4, *b=passes[slot*2+1].data()+pixel*4;
  a[0]=Key(key); a[1]=coverage; a[2]=(key & HdCycles::kDeepKeyVolume) ? back*weight*samples : id;
  a[3]=weight*z; b[0]=rgb[0]*samples; b[1]=rgb[1]; b[2]=rgb[2]*samples; b[3]=weight;
}
void Flatten(const std::vector<DeepSample> &layers, std::array<float, 4> expected)
{
  std::array<float, 4> result{};
  float covered=0, transmit=1;
  for (const auto &layer : layers) {
    const float behind=std::max(1-covered,1e-6f);
    for (int c=0;c<3;++c) result[c]+=transmit*layer.rgb[c]/behind;
    const float alpha=std::clamp(layer.coverage/behind,0.0f,1.0f);
    result[3]+=transmit*alpha;
    transmit*=1-alpha; covered+=layer.coverage;
  }
  for (int c=0;c<4;++c) Near(result[c],expected[c],"flatten must preserve beauty RGBA");
}
void TransparentLayersAndAdaptiveSamples()
{
  Passes passes(6,std::vector<float>(8));
  Slot(passes,0,0,0x3f800003,0.25f,1,6,6,{0.1f,0.2f,0.05f},8,42);
  Slot(passes,1,0,0x3f800005,0.5f,1,2,2,{0.2f,0.05f,0.3f},8,13);
  Slot(passes,2,0,HdCycles::kDeepKeyBackground,0.25f,1,1,1,{0.01f,0.02f,0.03f},8);
  Slot(passes,0,1,0x3f800003,1,1,4,4,{0.7f,0.6f,0.5f},3,42);
  std::vector<DeepSample> layers;
  HdCycles::deep_samples_from_slots(passes,0,8,1,layers);
  Require(layers.size()==3,"three actual depth layers");
  Near(layers[0].z,2,"front layer sorted"); Near(layers[1].id,42,"object ID unscaled");
  Require(std::isinf(layers[2].z),"background has infinite camera depth");
  Flatten(layers,{0.31f,0.27f,0.38f,1});
  HdCycles::deep_samples_from_slots(passes,1,3,1,layers);
  Require(layers.size()==1,"second pixel independent");
  Flatten(layers,{0.7f,0.6f,0.5f,1});
}
void VolumeIntervals()
{
  Passes passes(4,std::vector<float>(4));
  Slot(passes,0,0,0x3fc00003,0.2f,0.8f,2,7,{0.1f,0.2f,0.3f},4);
  Slot(passes,1,0,0x3f800003,0.4f,0.5f,5,5,{0.3f,0.1f,0.1f},4,16);
  std::vector<DeepSample> layers;
  HdCycles::deep_samples_from_slots(passes,0,4,0.6f,layers);
  Require(layers.size()==2,"volume and surface remain separate");
  Near(layers[0].z,2,"weighted camera front depth"); Near(layers[0].z_back,5,"overlap clipped to next front");
  Near(layers[0].id,0,"volume has no surface id");
  Flatten(layers,{0.4f,0.3f,0.4f,0.6f});
}
void RouletteAndHoldouts()
{
  Passes passes(6,std::vector<float>(4));
  Slot(passes,0,0,0x3f800003,0.4f,1,1,1,{0.3f,0.1f,0.1f},2);
  Slot(passes,1,0,0x3f800005,-0.1f,1,2,2,{0.1f,0.1f,0.1f},2);
  Slot(passes,2,0,0x3f800007,0.2f,1,3,3,{0,0,0},2);
  std::vector<DeepSample> layers;
  HdCycles::deep_samples_from_slots(passes,0,2,0.5f,layers);
  Require(layers.size()==2,"negative roulette coverage merged");
  Flatten(layers,{0.4f,0.2f,0.2f,0.5f});
}
void CatchersAndZeroCoverageLight()
{
  Passes passes(4,std::vector<float>(4));
  Slot(passes,0,0,0x3fa00003,0,2,5,5,{0,0,0},4);
  Slot(passes,1,0,0x3f800003,0.2f,1,2,2,{0.2f,0.1f,0.1f},4);
  std::vector<DeepSample> layers;
  HdCycles::deep_samples_from_slots(passes,0,4,0.7f,layers);
  Near(layers.back().coverage,0.5f,"catcher receives beauty shadow alpha");
  Flatten(layers,{0.2f,0.1f,0.1f,0.7f});
  Slot(passes,0,0,0x3f800005,0,1,5,5,{0.1f,0.2f,0.3f},4);
  HdCycles::deep_samples_from_slots(passes,0,4,0.2f,layers);
  Near(layers.back().coverage,HdCycles::kDeepMinCoverage,"visible light retained by compositors");
  Flatten(layers,{0.3f,0.3f,0.4f,0.200001f});
}
void OverflowAndInvalidInput()
{
  Passes passes(4,std::vector<float>(4));
  Slot(passes,0,0,0x3f800003,1,1,1,1,{0.4f,0.4f,0.4f},1);
  Slot(passes,1,0,0x3f800005,0,1,4,4,{0.1f,0.2f,0.3f},1);
  std::vector<DeepSample> layers;
  HdCycles::deep_samples_from_slots(passes,0,1,1,layers);
  Require(layers.size()==1,"light behind fully covered pixel is conserved in front");
  Flatten(layers,{0.5f,0.6f,0.7f,1});
  HdCycles::deep_samples_from_slots(passes,0,0,1,layers); Require(layers.empty(),"zero samples rejected");
  HdCycles::deep_samples_from_slots(passes,1,1,1,layers); Require(layers.empty(),"short pass rejected");
}
}
int main()
{
  try {
    TransparentLayersAndAdaptiveSamples(); VolumeIntervals(); RouletteAndHoldouts();
    CatchersAndZeroCoverageLight(); OverflowAndInvalidInput();
    std::cout << "deep sample contracts: 5 groups passed\n";
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n'; return 1;
  }
}
