/* SPDX-License-Identifier: Apache-2.0 */
// Native file acceptance: deep_exr_verify DEEP.exr BEAUTY.exr [--volume]
#include <OpenImageIO/deepdata.h>
#include <OpenImageIO/imageio.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
void Require(bool ok,const std::string &message)
{
  if (!ok) throw std::runtime_error(message);
}
int Channel(const OIIO::ImageSpec &spec,const std::string &name)
{
  auto found=std::find(spec.channelnames.begin(),spec.channelnames.end(),name);
  Require(found!=spec.channelnames.end(),"missing channel "+name);
  return int(found-spec.channelnames.begin());
}
}
int main(int argc,char **argv)
{
  if (argc<3 || argc>4) {
    std::cerr << "usage: deep_exr_verify DEEP.exr BEAUTY.exr [--volume]\n"; return 2;
  }
  try {
    auto input=OIIO::ImageInput::open(argv[1]);
    Require(bool(input),"cannot open native deep EXR");
    const OIIO::ImageSpec deepSpec=input->spec();
    Require(deepSpec.deep,"image is flat: expected native deep storage");
    OIIO::DeepData data;
    Require(input->read_native_deep_image(0,0,data),input->geterror());
    Require(input->close(),input->geterror());
    const std::array<int,4> rgba={Channel(deepSpec,"R"),Channel(deepSpec,"G"),
                                Channel(deepSpec,"B"),Channel(deepSpec,"A")};
    const int z=Channel(deepSpec,"Z"),back=Channel(deepSpec,"ZBack");
    Channel(deepSpec,"id");
    auto flat=OIIO::ImageInput::open(argv[2]);
    Require(bool(flat),"cannot open matching beauty EXR");
    const OIIO::ImageSpec flatSpec=flat->spec();
    Require(!flatSpec.deep,"beauty must be flat");
    Require(deepSpec.x==flatSpec.x && deepSpec.y==flatSpec.y &&
            deepSpec.width==flatSpec.width && deepSpec.height==flatSpec.height,
            "deep and beauty data windows differ");
    const std::array<int,4> flatRgba={Channel(flatSpec,"R"),Channel(flatSpec,"G"),
                                    Channel(flatSpec,"B"),Channel(flatSpec,"A")};
    const size_t pixels=size_t(flatSpec.width)*size_t(flatSpec.height);
    std::vector<float> beauty(pixels*size_t(flatSpec.nchannels));
    Require(flat->read_image(0,0,0,flatSpec.nchannels,OIIO::TypeDesc::FLOAT,beauty.data()),flat->geterror());
    Require(flat->close(),flat->geterror());
    size_t multipleDepthPixels=0,volumeSamples=0,totalSamples=0;
    float maxError=0;
    for (size_t pixel=0;pixel<pixels;++pixel) {
      const int count=data.samples(int64_t(pixel));
      totalSamples+=size_t(count);
      int finiteDepths=0;
      float previousFront=-std::numeric_limits<float>::infinity(),previousBack=previousFront;
      float transmittance=1;
      std::array<float,4> flattened{};
      for (int sample=0;sample<count;++sample) {
        const float front=data.deep_value(int64_t(pixel),z,sample);
        const float end=data.deep_value(int64_t(pixel),back,sample);
        Require(front>0 && !std::isnan(front) && end>=front,"invalid native depth interval");
        Require(front>previousFront && front>=previousBack,"unsorted or overlapping depth intervals");
        finiteDepths+=std::isfinite(front)?1:0;
        volumeSamples+=(std::isfinite(end) && end>front)?1:0;
        previousFront=front; previousBack=end;
        const float alpha=data.deep_value(int64_t(pixel),rgba[3],sample);
        Require(std::isfinite(alpha) && alpha>=0 && alpha<=1,"invalid deep coverage");
        for (int c=0;c<3;++c) {
          const float value=data.deep_value(int64_t(pixel),rgba[c],sample);
          Require(std::isfinite(value),"non-finite deep color");
          flattened[c]+=transmittance*value;
        }
        flattened[3]+=transmittance*alpha;
        transmittance*=1-alpha;
      }
      multipleDepthPixels+=finiteDepths>1?1:0;
      for (int c=0;c<4;++c) {
        const float expected=beauty[pixel*size_t(flatSpec.nchannels)+size_t(flatRgba[c])];
        Require(std::isfinite(expected),"non-finite beauty");
        maxError=std::max(maxError,std::abs(flattened[c]-expected));
      }
    }
    Require(totalSamples>0,"empty deep output");
    Require(multipleDepthPixels>0,"no pixel has multiple actual finite depths");
    if (argc==4) {
      Require(std::string(argv[3])=="--volume","unknown option");
      Require(volumeSamples>0,"no nonzero volume depth intervals");
    }
    Require(maxError<0.005f,"deep flatten differs from beauty (max error "+std::to_string(maxError)+")");
    std::cout << "{\"native_deep\":true,\"samples\":" << totalSamples
              << ",\"multiple_depth_pixels\":" << multipleDepthPixels
              << ",\"volume_samples\":" << volumeSamples
              << ",\"flatten_max_error\":" << maxError << "}\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n'; return 1;
  }
}
