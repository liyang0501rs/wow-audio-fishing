#import <CoreAudio/CoreAudio.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#import <Foundation/Foundation.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

typedef struct {
    atomic_bool ready;
    atomic_int failed;
    // Single producer (Core Audio callback) and single consumer (socket writer).
    atomic_size_t written;
    atomic_size_t consumed;
    unsigned char *bytes;
    size_t capacity;
} Capture;

static OSStatus ReadProperty(AudioObjectID object, AudioObjectPropertySelector selector,
                             UInt32 qualifierSize, const void *qualifier, UInt32 size, void *value) {
    AudioObjectPropertyAddress address = {
        selector, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
    };
    return AudioObjectGetPropertyData(object, &address, qualifierSize, qualifier, &size, value);
}

static OSStatus CaptureAudio(AudioObjectID device, const AudioTimeStamp *now,
                             const AudioBufferList *input, const AudioTimeStamp *inputTime,
                             AudioBufferList *output, const AudioTimeStamp *outputTime,
                             void *context) {
    Capture *capture = context;
    if (!atomic_load(&capture->ready) || atomic_load(&capture->failed) || !input ||
        !input->mNumberBuffers || !input->mBuffers[0].mDataByteSize) {
        return noErr;
    }
    const AudioBuffer *buffer = &input->mBuffers[0];
    if (input->mNumberBuffers != 1 || buffer->mNumberChannels != 1 ||
        !buffer->mData || buffer->mDataByteSize % sizeof(float)) {
        atomic_store(&capture->failed, EINVAL);
        return noErr;
    }
    // A temporarily busy socket must not block or stop the realtime callback.
    size_t size = buffer->mDataByteSize;
    size_t written = atomic_load(&capture->written);
    size_t consumed = atomic_load(&capture->consumed);
    if (size > capture->capacity - (written - consumed)) {
        atomic_store(&capture->failed, ENOBUFS);
        return noErr;
    }
    size_t start = written % capture->capacity;
    size_t first = MIN(size, capture->capacity - start);
    memcpy(capture->bytes + start, buffer->mData, first);
    if (first < size) {
        memcpy(capture->bytes, (const unsigned char *)buffer->mData + first, size - first);
    }
    atomic_store(&capture->written, written + size);
    return noErr;
}

static int RunTap(int socket, pid_t pid) {
    AudioObjectID process = kAudioObjectUnknown;
    OSStatus status = ReadProperty(kAudioObjectSystemObject, kAudioHardwarePropertyTranslatePIDToProcessObject,
                                   sizeof(pid), &pid, sizeof(process), &process);
    if (status || process == kAudioObjectUnknown) {
        dprintf(socket, "error no-process %d\n", (int)status);
        return 1;
    }

    CATapDescription *description = [[CATapDescription alloc] initMonoMixdownOfProcesses:@[@(process)]];
    description.privateTap = YES;
    description.muteBehavior = CATapUnmuted;
    AudioObjectID tap = kAudioObjectUnknown, aggregate = kAudioObjectUnknown;
    AudioDeviceIOProcID callback = NULL;
    AudioStreamBasicDescription format = {0};
    CFStringRef tapUID = NULL;
    NSDictionary *properties = nil;
    Capture capture = {0};
    bool started = false;
    const char *step = "create-tap";
    int result = 1;

    status = AudioHardwareCreateProcessTap(description, &tap);
    if (status) goto cleanup;
    step = "tap-format";
    status = ReadProperty(tap, kAudioTapPropertyFormat, 0, NULL, sizeof(format), &format);
    if (status) goto cleanup;
    if (!isfinite(format.mSampleRate) || format.mSampleRate < 8000 || format.mSampleRate > 384000 ||
        format.mFormatID != kAudioFormatLinearPCM || !(format.mFormatFlags & kAudioFormatFlagIsFloat) ||
        (format.mFormatFlags & kAudioFormatFlagIsBigEndian) || format.mBitsPerChannel != 32 ||
        format.mBytesPerFrame != sizeof(float) || format.mChannelsPerFrame != 1) {
        status = kAudioHardwareUnsupportedOperationError;
        goto cleanup;
    }
    // Buffer at most half a second; sustained backlog is still a capture failure.
    step = "allocate-audio-buffer";
    capture.capacity = (size_t)ceil(format.mSampleRate / 2) * sizeof(float);
    capture.bytes = calloc(1, capture.capacity);
    if (!capture.bytes) {
        status = ENOMEM;
        goto cleanup;
    }
    step = "tap-uid";
    status = ReadProperty(tap, kAudioTapPropertyUID, 0, NULL, sizeof(tapUID), &tapUID);
    if (status || !tapUID) goto cleanup;
    properties = @{
        @kAudioAggregateDeviceNameKey: @"UU Fishing capture",
        @kAudioAggregateDeviceUIDKey: NSUUID.UUID.UUIDString,
        @kAudioAggregateDeviceIsPrivateKey: @YES,
        @kAudioAggregateDeviceTapAutoStartKey: @YES,
        @kAudioAggregateDeviceTapListKey: @[
            @{@kAudioSubTapUIDKey: (__bridge NSString *)tapUID, @kAudioSubTapDriftCompensationKey: @YES}
        ]
    };
    step = "create-device";
    status = AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)properties, &aggregate);
    if (status) goto cleanup;
    step = "register-input";
    status = AudioDeviceCreateIOProcID(aggregate, CaptureAudio, &capture, &callback);
    if (status) goto cleanup;
    step = "start-input";
    status = AudioDeviceStart(aggregate, callback);
    if (status) goto cleanup;
    started = true;
    step = "audio-pipe";
    if (dprintf(socket, "rate %.0f\n", format.mSampleRate) < 0 ||
        fcntl(socket, F_SETFL, O_NONBLOCK) == -1) {
        status = errno;
        goto cleanup;
    }
    atomic_store(&capture.ready, true);
    struct pollfd parent = {.fd = socket};
    while (!(status = atomic_load(&capture.failed))) {
        size_t consumed = atomic_load(&capture.consumed);
        size_t pending = atomic_load(&capture.written) - consumed;
        parent.events = POLLIN | (pending ? POLLOUT : 0);
        // Recheck shortly when the callback has not yet queued another block.
        int event = poll(&parent, 1, 5);
        if (event > 0 && (parent.revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL))) {
            result = 0;
            break;
        }
        if (event < 0 && errno != EINTR) {
            status = errno;
            break;
        }
        if (event > 0 && (parent.revents & POLLOUT)) {
            size_t start = consumed % capture.capacity;
            size_t count = MIN(pending, capture.capacity - start);
            ssize_t sent = write(socket, capture.bytes + start, count);
            if (sent > 0) {
                atomic_store(&capture.consumed, consumed + (size_t)sent);
            } else if (sent < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
                status = errno;
                break;
            }
        }
        if (kill(pid, 0) == -1 && errno == ESRCH) {
            step = "process-exited";
            break;
        }
    }

cleanup:
    atomic_store(&capture.ready, false);
    if (started) AudioDeviceStop(aggregate, callback);
    if (callback) AudioDeviceDestroyIOProcID(aggregate, callback);
    if (aggregate != kAudioObjectUnknown) AudioHardwareDestroyAggregateDevice(aggregate);
    if (tap != kAudioObjectUnknown) AudioHardwareDestroyProcessTap(tap);
    if (tapUID) CFRelease(tapUID);
    free(capture.bytes);
    if (result && !started) dprintf(socket, "error %s %d\n", step, (int)status);
    if (atomic_load(&capture.failed) == ENOBUFS) step = "audio-backlog";
    if (result) NSLog(@"WoW audio capture stopped: %s (%d)", step, (int)status);
    return result;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        char *end = NULL;
        long pid = argc == 3 ? strtol(argv[2], &end, 10) : 0;
        if (pid <= 0 || pid > INT_MAX || !end || *end) return 2;
        struct sockaddr_un address = {.sun_family = AF_UNIX};
        if (strlen(argv[1]) >= sizeof(address.sun_path)) return 2;
        strcpy(address.sun_path, argv[1]);
        signal(SIGPIPE, SIG_IGN);
        int connection = socket(AF_UNIX, SOCK_STREAM, 0);
        if (connection < 0) return 2;
        int result = connect(connection, (struct sockaddr *)&address, sizeof(address)) == 0
                     ? RunTap(connection, (pid_t)pid) : 2;
        close(connection);
        return result;
    }
}
