/* SPDX-License-Identifier: Apache-2.0 */
// Native file acceptance: deep_exr_verify DEEP.exr BEAUTY.exr [--volume]
//   [--expect-full WIDTH HEIGHT] [--expect-data X Y WIDTH HEIGHT]
//   [--expect-aspect ASPECT] [--expect-front-z CAMERA_Z]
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
  if (argc<3) {
    std::cerr << "usage: deep_exr_verify DEEP.exr BEAUTY.exr [--volume] "
                 "[--expect-full W H] [--expect-data X Y W H] "
                 "[--expect-aspect A] [--expect-front-z Z]\n"; return 2;
  }
  try {
    bool requireVolume=false;
    std::vector<int> expectedFull,expectedData;
    float expectedAspect=0,expectedFront=0;
    for (int arg=3;arg<argc;++arg) {
      const std::string option=argv[arg];
      const auto integerArguments=[&](int count) {
        Require(arg+count<argc,"missing values for "+option);
        std::vector<int> values;
        for (int i=0;i<count;++i) values.push_back(std::stoi(argv[++arg]));
        return values;
      };
      if (option=="--volume") requireVolume=true;
      else if (option=="--expect-full") expectedFull=integerArguments(2);
      else if (option=="--expect-data") expectedData=integerArguments(4);
      else if (option=="--expect-aspect" || option=="--expect-front-z") {
        Require(arg+1<argc,"missing value for "+option);
        const float value=std::stof(argv[++arg]);
        Require(std::isfinite(value) && value>0,"invalid value for "+option);
        if (option=="--expect-aspect") expectedAspect=value;
        else expectedFront=value;
      }
      else throw std::runtime_error("unknown option "+option);
    }
    auto input=OIIO::ImageInput::open(argv[1]);
    Require(bool(input),"cannot open native deep EXR");
    const OIIO::ImageSpec deepSpec=input->spec();
    Require(deepSpec.deep,"image is flat: expected native deep storage");
    if (!expectedFull.empty()) Require(deepSpec.full_x==0 && deepSpec.full_y==0 &&
        deepSpec.full_width==expectedFull[0] && deepSpec.full_height==expectedFull[1],
        "deep full window differs from the authored product");
    if (!expectedData.empty()) Require(deepSpec.x==expectedData[0] && deepSpec.y==expectedData[1] &&
        deepSpec.width==expectedData[2] && deepSpec.height==expectedData[3],
        "deep data window differs from the authored product");
    if (expectedAspect>0) Require(std::abs(deepSpec.get_float_attribute("PixelAspectRatio",1)-expectedAspect)<1e-6f,
        "deep pixel aspect differs from the authored product");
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
    Require(deepSpec.full_x==flatSpec.full_x && deepSpec.full_y==flatSpec.full_y &&
            deepSpec.full_width==flatSpec.full_width && deepSpec.full_height==flatSpec.full_height,
            "deep and beauty full windows differ");
    Require(std::abs(deepSpec.get_float_attribute("PixelAspectRatio",1)-
                     flatSpec.get_float_attribute("PixelAspectRatio",1))<1e-6f,
            "deep and beauty pixel aspect ratios differ");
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
        if (sample==0 && expectedFront>0) Require(std::abs(front-expectedFront)<0.005f,
            "first native depth does not match the product camera");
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
    if (requireVolume) Require(volumeSamples>0,"no nonzero volume depth intervals");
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
