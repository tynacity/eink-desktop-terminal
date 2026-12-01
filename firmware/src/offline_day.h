#pragma once
#include <stddef.h>
#include <stdint.h>

void offlineSetup(uint8_t *frame, size_t frameBytes, void (*drawFull)());
bool offlineCommand(const char *line);
void offlineTick();
void offlineStop();
bool offlineBlocksFrame();
void offlineOnlineFrame(uint32_t crc);
