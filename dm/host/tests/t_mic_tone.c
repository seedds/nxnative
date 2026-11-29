// Plays a steady 1 kHz sine into a named CoreAudio output device (BlackHole 2ch by default): the microphone
// loopback check. BlackHole's output is its input, so what this plays is what the host's microphone capture
// receives, and the game's input stream or AudioIn can be checked against a known tone instead of silence.
// usage: t_mic_tone [device name substring] [seconds] [amplitude 0..1]
//   t_mic_tone "BlackHole 2ch" 8 0.25
#include <AudioToolbox/AudioToolbox.h>
#include <CoreAudio/CoreAudio.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static double phase, step = 2.0 * M_PI * 1000.0 / 48000.0;
static float amplitude = 0.25f;

static OSStatus tone_render(void *ctx, AudioUnitRenderActionFlags *flags, const AudioTimeStamp *ts, UInt32 bus, UInt32 frames, AudioBufferList *io) {
    (void)ctx; (void)flags; (void)ts; (void)bus; (void)frames;
    for (UInt32 b = 0; b < io->mNumberBuffers; b++) {
        float *out = io->mBuffers[b].mData;
        UInt32 channels = io->mBuffers[b].mNumberChannels ? io->mBuffers[b].mNumberChannels : 1;
        UInt32 samples = io->mBuffers[b].mDataByteSize / (UInt32)sizeof(float);
        for (UInt32 i = 0; i < samples; i += channels) {
            float value = (float)(amplitude * sin(phase));
            for (UInt32 c = 0; c < channels && i + c < samples; c++) out[i + c] = value;
            phase += step;
            if (phase > 2.0 * M_PI) phase -= 2.0 * M_PI;
        }
    }
    return noErr;
}

static AudioDeviceID find_device(const char *wanted) {
    AudioObjectPropertyAddress address = { kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain };
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &address, 0, NULL, &size) != noErr || !size) return kAudioObjectUnknown;
    AudioDeviceID *devices = malloc(size);
    if (!devices) return kAudioObjectUnknown;
    AudioDeviceID found = kAudioObjectUnknown;
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, NULL, &size, devices) == noErr) {
        for (UInt32 i = 0; i < size / sizeof *devices && found == kAudioObjectUnknown; i++) {
            AudioObjectPropertyAddress name_address = { kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain };
            CFStringRef name = NULL; UInt32 name_size = sizeof name; char text[256] = {0};
            if (AudioObjectGetPropertyData(devices[i], &name_address, 0, NULL, &name_size, &name) == noErr && name) {
                if (CFStringGetCString(name, text, sizeof text, kCFStringEncodingUTF8) && strstr(text, wanted)) found = devices[i];
                CFRelease(name);
            }
        }
    }
    free(devices);
    return found;
}

int main(int argc, char **argv) {
    const char *wanted = argc > 1 ? argv[1] : "BlackHole 2ch";
    int seconds = argc > 2 ? atoi(argv[2]) : 8;
    if (argc > 3) amplitude = (float)atof(argv[3]);
    AudioDeviceID device = find_device(wanted);
    if (device == kAudioObjectUnknown) { printf("no output device matching \"%s\"\n", wanted); return 2; }
    AudioComponentDescription description = { kAudioUnitType_Output, kAudioUnitSubType_HALOutput, kAudioUnitManufacturer_Apple, 0, 0 };
    AudioComponent component = AudioComponentFindNext(NULL, &description);
    AudioUnit unit = NULL;
    if (!component || AudioComponentInstanceNew(component, &unit)) { puts("no HAL output unit"); return 2; }
    UInt32 enable = 1, disable = 0;
    OSStatus status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Output, 0, &enable, sizeof enable);
    if (!status) status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Input, 1, &disable, sizeof disable);
    if (!status) status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &device, sizeof device);
    AudioStreamBasicDescription format = {0};
    format.mSampleRate = 48000; format.mFormatID = kAudioFormatLinearPCM;
    format.mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked;
    format.mChannelsPerFrame = 2; format.mBitsPerChannel = 32;
    format.mBytesPerFrame = 4 * format.mChannelsPerFrame; format.mFramesPerPacket = 1; format.mBytesPerPacket = format.mBytesPerFrame;
    if (!status) status = AudioUnitSetProperty(unit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0, &format, sizeof format);
    AURenderCallbackStruct callback = { tone_render, NULL };
    if (!status) status = AudioUnitSetProperty(unit, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0, &callback, sizeof callback);
    if (!status) status = AudioUnitInitialize(unit);
    if (!status) status = AudioOutputUnitStart(unit);
    if (status) { printf("cannot start the tone (status %d)\n", (int)status); return 1; }
    printf("1 kHz tone at %.2f full scale into \"%s\" for %d s\n", amplitude, wanted, seconds);
    fflush(stdout);
    usleep((useconds_t)seconds * 1000000);
    AudioOutputUnitStop(unit);
    AudioUnitUninitialize(unit);
    AudioComponentInstanceDispose(unit);
    puts("tone done");
    return 0;
}
