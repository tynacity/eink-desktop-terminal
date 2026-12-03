#pragma once
#include <stddef.h>
#include <stdint.h>

void offlineSetup(uint8_t *frame, const uint8_t *previous, size_t frameBytes, void (*drawFull)(),
                  void (*drawMinute)(bool,uint32_t), bool (*minuteReady)());
bool offlineCommand(const char *line);
void offlineTick();
void offlineStop();
bool offlineBlocksFrame();
void offlineOnlineFrame(uint32_t crc);
