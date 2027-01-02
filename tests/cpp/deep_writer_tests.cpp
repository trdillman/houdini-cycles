/* SPDX-License-Identifier: Apache-2.0 */
#include "../../src/hdCycles/deep_output.h"
#include <OpenImageIO/deepdata.h>
#include <OpenImageIO/imageio.h>
#include <array>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {
void Require(bool ok,const char *message)
{
  if (!ok) throw std::runtime_error(message);
}
class NativeSlotTile final : public ccl::OutputDriver::Tile {
 public:
  NativeSlotTile() : Tile(ccl::make_int2(0,0),ccl::make_int2(2,2),ccl::make_int2(2,2),"","") {}
  int get_num_samples() const override { return 8; }
  bool set_pass_pixels(ccl::string_view,int,const float *) const override { return false; }
  bool get_pass_pixels(ccl::string_view name,int channels,float *out) const override
  {
    const std::string pass(name);
    for (int pixel=0;pixel<4;++pixel) {
      const float shade=float(pixel+1)/4;
      if (pass=="DeepSampleCount" && channels==1) out[pixel]=1;
      else if (pass=="DeepBeauty" && channels==4) {
        const float value[4]={shade*0.3f,shade*0.4f,shade*0.1f,0.75f};
        std::copy(value,value+4,out+pixel*4);
      }
      else if (pass=="Deep00" && channels==4) {
        const float value[4]={1.000001f,0.5f,19,2};
        std::copy(value,value+4,out+pixel*4);
      }
      else if (pass=="Deep01" && channels==4) {
        const float value[4]={shade*0.1f*8,shade*0.1f,shade*0.05f*8,1};
        std::copy(value,value+4,out+pixel*4);
      }
      else if (pass=="Deep02" && channels==4) {
        const float value[4]={1.000002f,0.25f,23,5};
        std::copy(value,value+4,out+pixel*4);
      }
      else if (pass=="Deep03" && channels==4) {
        const float value[4]={shade*0.2f*8,shade*0.3f,shade*0.05f*8,1};
        std::copy(value,value+4,out+pixel*4);
      }
      else return false;
    }
    return true;
  }
};
}
int main(int argc,char **argv)
{
  try {
    Require(argc==2,"usage: deep_writer_tests SCRATCH_DIRECTORY");
    const std::filesystem::path root=std::filesystem::absolute(argv[1]);
    std::filesystem::create_directories(root);
    const std::string path=(root/"native_slots.exr").string();
    NativeSlotTile tile;
    for (int repeat=0;repeat<2;++repeat) {
      Require(HdCycles::WriteDeepOutput(tile,2,"DeepSampleCount","DeepBeauty",1,
        ccl::make_int2(0,0),ccl::make_int2(2,2),true,"","",path,1.25f),"native writer failed");
    }
    auto input=OIIO::ImageInput::open(path);
    Require(bool(input),"deep EXR did not reopen");
    Require(input->spec().deep,"writer produced flat storage");
    Require(input->spec().nchannels==10,"RGB opacity channel count");
    Require(input->spec().get_float_attribute("PixelAspectRatio")==1.25f,
      "product pixel aspect metadata changed");
    OIIO::DeepData data;
    Require(input->read_native_deep_image(0,0,data),"cannot read native deep samples");
    Require(input->close(),"close deep EXR");
    for (int pixel=0;pixel<4;++pixel) {
      Require(data.samples(pixel)==2,"writer lost a per-pixel depth");
      Require(data.deep_value(pixel,7,0)==2 && data.deep_value(pixel,7,1)==5,"camera Z depths changed");
      Require(data.deep_value(pixel,9,0)==19 && data.deep_value(pixel,9,1)==23,"object IDs changed");
      const int sourcePixel=(1-pixel/2)*2+pixel%2;
      const float shade=float(sourcePixel+1)/4;
      const float red=data.deep_value(pixel,0,0)+0.5f*data.deep_value(pixel,0,1);
      Require(std::abs(red-shade*0.3f)<1e-5f,"flattened red or raster row flip changed");
      Require(data.deep_value(pixel,3,0)==0.5f && data.deep_value(pixel,3,1)==0.5f,"coverage changed");
      Require(data.deep_value(pixel,4,0)==0.5f,"color opacity channel changed");
    }
    const std::string beautyPath=(root/"native_beauty.exr").string();
    OIIO::ImageSpec beautySpec(2,2,4,OIIO::TypeDesc::FLOAT);
    beautySpec.channelnames={"R","G","B","A"};
    beautySpec.attribute("PixelAspectRatio",1.25f);
    std::array<float,16> beautyPixels{};
    for (int pixel=0;pixel<4;++pixel) {
      const int sourcePixel=(1-pixel/2)*2+pixel%2;
      const float shade=float(sourcePixel+1)/4;
      const float rgba[4]={shade*0.3f,shade*0.4f,shade*0.1f,0.75f};
      std::copy(rgba,rgba+4,beautyPixels.data()+pixel*4);
    }
    auto beautyOut=OIIO::ImageOutput::create(beautyPath);
    Require(bool(beautyOut) && beautyOut->open(beautyPath,beautySpec),"create independent beauty reference");
    Require(beautyOut->write_image(OIIO::TypeDesc::FLOAT,beautyPixels.data()) && beautyOut->close(),
      "write independent beauty reference");
    std::cout << "deep writer native I/O: round-trip, overwrite, 8 samples, row flip passed\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n'; return 1;
  }
}
