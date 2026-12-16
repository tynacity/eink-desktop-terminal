#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>
#include <cerrno>
#include <cctype>
#include <cstdlib>
#include <cstring>

#include "vendor/Display_EPD_W21.h"
#include "vendor/Display_EPD_W21_spi.h"
#include "offline_day.h"

static_assert(A14 == 13 && A15 == 12 && A16 == 14 && A17 == 27,
              "Select WEMOS LOLIN32 for the ESP32-L pin mapping.");

static constexpr size_t kFrameBytes = EPD_WIDTH * EPD_HEIGHT / 8;
static uint8_t frame[kFrameBytes];
static uint8_t previousFrame[kFrameBytes];
static char command[80];
static size_t commandLength = 0;
static bool commandOverflow = false;
static bool partialActive = false;
static uint8_t partialCount = 0;
static uint8_t fastCount = 5;  // First fast request after reboot establishes a full baseline.
static uint32_t partialUpdatedAt = 0;
static constexpr uint32_t kPartialIdleMs = 15000;
static bool minuteValid = false;
static uint32_t minuteCrc = 0;
static constexpr uint32_t kMinuteWakeDelayMs = 54000;

enum class Refresh { Full, Fast, Base, Partial, MinuteBase, MinutePartial };

static void sleepPartial() {
    if (!partialActive) return;
    SPI.beginTransaction(SPISettings(10000000, MSBFIRST, SPI_MODE0));
    EPD_DeepSleep();
    SPI.endTransaction();
    partialActive = false;
}

static void announceReady() {
    Serial.println("SENSOR EINK1 SHT4X");
    Serial.println("OFFLINE EINK1 LINK1");
    Serial.println("OFFLINE EINK1 TERM1");
    Serial.println("OFFLINE EINK1 DAY1");
    Serial.printf("READY EINK1 %d %d %u\n", EPD_WIDTH, EPD_HEIGHT,
                  static_cast<unsigned>(kFrameBytes));
}

// Preserve both sensor checksums over USB. No I2C traffic until explicitly requested.
static bool readEnvironment(uint8_t (&sample)[6]) {
    static bool started = false;
    if (!started) {
        if (!Wire.begin(21, 22, 100000)) return false;
        Wire.setTimeOut(25);
        started = true;
    }
    constexpr uint8_t address = 0x44;
    Wire.beginTransmission(address);
    Wire.write(0xFD);  // High precision, no heater.
    if (Wire.endTransmission() != 0) return false;
    delay(12);
    if (Wire.requestFrom(address, sizeof(sample), true) != sizeof(sample)) return false;
    for (auto &byte : sample) byte = Wire.read();
    return true;
}

static void drawOfflineFull() {
    sleepPartial();
    minuteValid = false;
    fastCount = 5;
    SPI.beginTransaction(SPISettings(10000000, MSBFIRST, SPI_MODE0));
    EPD_Init();
    EPD_WhiteScreen_ALL(frame);
    EPD_DeepSleep();
    SPI.endTransaction();
}

// Online and autonomous minutes use exactly the same panel waveforms and baseline.
static void drawBase(bool minute, uint32_t checksum) {
    EPD_Init();
    EPD_SetRAMValue_BaseMap(frame);
    EPD_Init_Part();
    memcpy(previousFrame, frame, kFrameBytes);
    partialActive = true;
    partialCount = 0;
    fastCount = 5;
    partialUpdatedAt = millis();
    minuteValid = minute;
    minuteCrc = checksum;
}

static void drawMinutePartial(uint32_t checksum) {
    EPD_Init_Part();
    EPD_Dis_PartAll(frame, previousFrame);
    EPD_DeepSleep();
    memcpy(previousFrame, frame, kFrameBytes);
    partialUpdatedAt = millis();
    minuteCrc = checksum;
    minuteValid = ++partialCount < 5;
}

static bool minuteReady() {
    return minuteValid && !partialActive && millis() - partialUpdatedAt >= kMinuteWakeDelayMs;
}

static void drawOfflineMinute(bool full, uint32_t checksum) {
    sleepPartial();
    SPI.beginTransaction(SPISettings(10000000, MSBFIRST, SPI_MODE0));
    if (full) drawBase(true, checksum);
    else drawMinutePartial(checksum);
    SPI.endTransaction();
}

static bool parseNumber(const char *&cursor, uint32_t &value, int base, char separator) {
    if (!(base == 10 ? isdigit(static_cast<unsigned char>(*cursor))
                    : isxdigit(static_cast<unsigned char>(*cursor)))) return false;
    char *end;
    errno = 0;
    unsigned long parsed = strtoul(cursor, &end, base);
    if (errno == ERANGE || parsed > UINT32_MAX || *end != separator) return false;
    value = static_cast<uint32_t>(parsed);
    cursor = end + (separator != '\0');
    return true;
}

static bool parseFrame(const char *line, Refresh &refresh,
                       uint32_t &id, uint32_t &length, uint32_t &crc, uint32_t &baseCrc) {
    const char *cursor;
    if (strncmp(line, "FRAME ", 6) == 0) {
        refresh = Refresh::Full;
        cursor = line + 6;
    } else if (strncmp(line, "FAST ", 5) == 0) {
        refresh = Refresh::Fast;
        cursor = line + 5;
    } else if (strncmp(line, "BASE ", 5) == 0) {
        refresh = Refresh::Base;
        cursor = line + 5;
    } else if (strncmp(line, "PART ", 5) == 0) {
        refresh = Refresh::Partial;
        cursor = line + 5;
    } else if (strncmp(line, "MBASE ", 6) == 0) {
        refresh = Refresh::MinuteBase;
        cursor = line + 6;
    } else if (strncmp(line, "MPART ", 6) == 0) {
        refresh = Refresh::MinutePartial;
        cursor = line + 6;
    } else return false;
    if (!parseNumber(cursor, id, 10, ' ') ||
        !parseNumber(cursor, length, 10, ' ')) return false;
    if (refresh == Refresh::MinutePartial) {
        if (strlen(cursor) != 17 || cursor[8] != ' ' ||
            strspn(cursor, "0123456789abcdefABCDEF") != 8 || !parseNumber(cursor, crc, 16, ' ')) return false;
    }
    if (strlen(cursor) != 8) return false;
    for (unsigned i = 0; i < 8; ++i)
        if (!isxdigit(static_cast<unsigned char>(cursor[i]))) return false;
    return parseNumber(cursor, refresh == Refresh::MinutePartial ? baseCrc : crc, 16, '\0');
}

static uint32_t frameCrc32() {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint8_t byte : frame) {
        crc ^= byte;
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((crc & 1) ? 0xEDB88320u : 0u);
    }
    return ~crc;
}

static void receiveFrame(uint32_t id, uint32_t expectedCrc, Refresh refresh) {
    Serial.printf("SEND %lu\n", static_cast<unsigned long>(id));
    size_t received = 0;
    const uint32_t started = millis();
    uint32_t lastByte = started;
    while (received < kFrameBytes) {
        if (millis() - started >= 12000 || millis() - lastByte >= 2000) {
            while (Serial.available()) Serial.read();
            Serial.printf("ERR TIMEOUT %lu\n", static_cast<unsigned long>(id));
            return;
        }
        size_t available = Serial.available();
        if (available) {
            size_t count = min(available, kFrameBytes - received);
            received += Serial.readBytes(frame + received, count);
            lastByte = millis();
        } else {
            delay(1);
        }
    }
    const uint32_t receivedAt = millis();
    if (frameCrc32() != expectedCrc) {
        Serial.printf("ERR CRC %lu\n", static_cast<unsigned long>(id));
        return;
    }

    Serial.printf("RECEIVED %lu\n", static_cast<unsigned long>(id));
    const uint32_t displayStarted = millis();
    if (refresh != Refresh::Partial) sleepPartial();
    minuteValid = false;
    if (refresh == Refresh::Fast && fastCount >= 5) refresh = Refresh::Full;
    SPI.beginTransaction(SPISettings(10000000, MSBFIRST, SPI_MODE0));
    const char *mode;
    if (refresh == Refresh::Base || refresh == Refresh::MinuteBase) {
        mode = refresh == Refresh::MinuteBase ? "MINUTE_FULL" : "BASE";
        drawBase(refresh == Refresh::MinuteBase, expectedCrc);
    } else if (refresh == Refresh::MinutePartial) {
        mode = "WAKE_PART";
        drawMinutePartial(expectedCrc);
    } else if (refresh == Refresh::Partial) {
        mode = "PART";
        EPD_Dis_PartAll(frame, previousFrame);
        memcpy(previousFrame, frame, kFrameBytes);
        partialUpdatedAt = millis();
        if (++partialCount >= 5) {
            EPD_DeepSleep();
            partialActive = false;
        }
    } else {
        if (refresh == Refresh::Fast) {
            mode = "FAST";
            EPD_Init_Fast();
            EPD_WhiteScreen_ALL_Fast(frame);
            ++fastCount;
        } else {
            mode = "FULL";
            EPD_Init();
            EPD_WhiteScreen_ALL(frame);
            fastCount = 0;
        }
        EPD_DeepSleep();
    }
    SPI.endTransaction();
    offlineOnlineFrame(expectedCrc);
    Serial.printf("[TIMING] %lu mode=%s rx_ms=%lu display_ms=%lu\n",
                  static_cast<unsigned long>(id), mode,
                  static_cast<unsigned long>(receivedAt - started),
                  static_cast<unsigned long>(millis() - displayStarted));
    Serial.printf("DONE %lu %08lX\n", static_cast<unsigned long>(id),
                  static_cast<unsigned long>(expectedCrc));
}

static void handleCommand() {
    if (strcmp(command, "HELLO") == 0) {
        announceReady();
        return;
    }
    if (strcmp(command, "CAPS") == 0) {
        Serial.println("CAPS EINK1 FAST BASE PART SLEEP");
        return;
    }
    if (strcmp(command, "ENV?") == 0) {
        uint8_t sample[6];
        if (readEnvironment(sample)) {
            Serial.print("ENV ");
            for (auto byte : sample) Serial.printf("%02X", static_cast<unsigned>(byte));
            Serial.println();
        } else {
            Serial.println("ENV -");
        }
        return;
    }
    if (strcmp(command, "SLEEP") == 0) {
        offlineStop();
        sleepPartial();
        minuteValid = false;
        Serial.println("SLEEPING");
        return;
    }
    if (strcmp(command, "MINUTE?") == 0) {
        Serial.println("MINUTE EINK1 WAKE 5");
        return;
    }
    if (offlineCommand(command)) return;
    uint32_t id, length, crc, baseCrc = 0;
    Refresh refresh;
    if (!parseFrame(command, refresh, id, length, crc, baseCrc)) {
        Serial.println("ERR HEADER");
    } else if (length != kFrameBytes) {
        Serial.printf("ERR LENGTH %lu\n", static_cast<unsigned long>(id));
    } else if (offlineBlocksFrame()) {
        Serial.printf("ERR INTERVAL %lu\n", static_cast<unsigned long>(id));
    } else if (refresh == Refresh::Partial && !partialActive) {
        Serial.printf("ERR BASE %lu\n", static_cast<unsigned long>(id));
    } else if (refresh == Refresh::MinutePartial && (!minuteValid || baseCrc != minuteCrc)) {
        Serial.printf("ERR BASE %lu\n", static_cast<unsigned long>(id));
    } else if (refresh == Refresh::MinutePartial && (partialActive || millis() - partialUpdatedAt < kMinuteWakeDelayMs)) {
        Serial.printf("ERR INTERVAL %lu\n", static_cast<unsigned long>(id));
    } else {
        receiveFrame(id, crc, refresh);
    }
}

void setup() {
    Serial.setRxBufferSize(4096);
    Serial.begin(460800);
    Serial.setTimeout(2500);
    pinMode(A14, INPUT);
    digitalWrite(A15, HIGH);
    digitalWrite(A16, HIGH);
    digitalWrite(A17, HIGH);
    pinMode(A15, OUTPUT);
    pinMode(A16, OUTPUT);
    pinMode(A17, OUTPUT);
    SPI.begin(18, -1, 23, 27);
    offlineSetup(frame, previousFrame, kFrameBytes, drawOfflineFull, drawOfflineMinute, minuteReady);
    delay(100);
    // Leave the retained picture untouched until a complete, valid frame arrives.
    announceReady();
}

void loop() {
    if (partialActive && millis() - partialUpdatedAt >= kPartialIdleMs) {
        sleepPartial();
        Serial.println("[EPD] Partial session timed out; sleeping. Send BASE to resume.");
    }
    while (Serial.available()) {
        char c = static_cast<char>(Serial.read());
        if (c == '\r') continue;
        if (c == '\n') {
            command[commandLength] = '\0';
            bool overflow = commandOverflow;
            bool nonempty = commandLength != 0;
            commandLength = 0;
            commandOverflow = false;
            if (overflow) Serial.println("ERR HEADER");
            else if (nonempty) handleCommand();
        } else if (commandLength < sizeof(command) - 1) {
            // Reject binary/NUL bytes in a command rather than truncating it.
            if (c < ' ' || c > '~') commandOverflow = true;
            else command[commandLength++] = c;
        } else {
            commandOverflow = true;
        }
    }
    offlineTick();
    delay(1);
}
