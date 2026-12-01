#include "offline_day.h"
#include <Arduino.h>
#include <esp_crc.h>
#include <esp_partition.h>
#include <esp_timer.h>
#include <algorithm>
#include <cstring>
#include <cinttypes>

namespace {
constexpr size_t sector = 4096, maxEntries = 32, chunk = 8192;
constexpr uint32_t tag = 0x314B4E45, format = 0x31594445, committed = 0x59414B4F;
struct Slot { uint32_t tag, generation, bytes, crc, check, commit; };
struct Header { uint32_t magic, midnight, interval, count; };
struct Entry { uint32_t minute, crc; };
static_assert(sizeof(Slot)==24 && sizeof(Header)==16 && sizeof(Entry)==8, "wire layout");
struct Day { Header head{}; Entry entries[maxEntries]{}; Slot slot{}; };
const esp_partition_t *part;
size_t slotBytes, frameBytes;
uint8_t *frame;
void (*drawFull)();
Day day;
int current = -1;
bool playing = false, clockSet = false, knownFrame = false, storageChecked = false;
uint32_t anchorEpoch, screenCrc, pageFrom, displayedAt;
int64_t anchorMs, protectedUntil, lastDraw = -1, checkedMinute = -1;
int64_t ms() { return esp_timer_get_time() / 1000; }
uint32_t now() { return clockSet ? anchorEpoch + (ms() - anchorMs) / 1000 : 0; }
uint32_t remaining() {
    int64_t left = protectedUntil - ms();
    return left > 0 ? static_cast<uint32_t>((left + 999) / 1000) : 0;
}
uint32_t limit() {
    if (!part || slotBytes <= sector + sizeof(Header)) return 0;
    return std::min(maxEntries, (slotBytes - sector - sizeof(Header)) / (frameBytes + sizeof(Entry)));
}
bool readAt(size_t address, void *dest, size_t length) {
    return esp_partition_read(part, address, dest, length) == ESP_OK;
}
bool writeAt(size_t address, const void *src, size_t length) {
    return esp_partition_write(part, address, src, length) == ESP_OK;
}
uint32_t crc(const void *src, size_t n, uint32_t prior = 0) {
    return esp_crc32_le(prior, static_cast<const uint8_t *>(src), n);
}
size_t pageOffset(int slot, const Header &h, unsigned i) {
    return slot * slotBytes + sector + sizeof(h) + h.count * sizeof(Entry) + i * frameBytes;
}
bool validate(int slot, Day &d) {
    size_t offset = slot * slotBytes + sector;
    Header &h = d.head;
    if (!readAt(offset, &h, sizeof(h)) || h.magic != format || h.count == 0 || h.count > limit()
        || (uint64_t(h.midnight) + 28800) % 86400 || h.midnight > UINT32_MAX - 86400
        || h.interval < 180 || h.interval > 86400
        || d.slot.bytes != sizeof(h) + h.count * (sizeof(Entry) + frameBytes)) return false;
    size_t entries = h.count * sizeof(Entry);
    if (!readAt(offset + sizeof(h), d.entries, entries) || d.entries[0].minute != 0) return false;
    uint32_t check = crc(d.entries, entries, crc(&h, sizeof(h)));
    for (unsigned i = 0; i < h.count; ++i) {
        const Entry &e = d.entries[i];
        if (e.minute >= 1440 || (i && e.minute <= d.entries[i-1].minute)
            || !readAt(pageOffset(slot, h, i), frame, frameBytes) || crc(frame, frameBytes) != e.crc)
            return false;
        check = crc(frame, frameBytes, check);
    }
    return check == d.slot.crc;
}
bool descriptor(int slot, Slot &s) {
    return readAt(slot * slotBytes, &s, sizeof(s)) && s.tag == tag &&
           s.check == crc(&s, offsetof(Slot, check));
}
bool mayUseStorage() {
    if (storageChecked) return true;
    // A valid descriptor proves initial adoption. Its peer may be half-erased after a power loss.
    Slot s{};
    if (descriptor(0, s) || descriptor(1, s)) return storageChecked = true;
    // On first adoption the entire partition must be erased.
    for (int slot = 0; slot < 2; ++slot) {
        for (size_t i = 0; i < slotBytes; i += sector) {
            if (!readAt(slot * slotBytes + i, frame, sector)) return false;
            for (size_t j = 0; j < sector; ++j) if (frame[j] != 0xFF) return false;
        }
    }
    return storageChecked = true;
}
void report() {
    Serial.printf("DAYSTATE %u %lu %lu ", unsigned(playing), (unsigned long)now(),
                  (unsigned long)(current < 0 ? 0 : day.head.midnight));
    if (current >= 0) Serial.printf("%08lX ", (unsigned long)day.slot.crc);
    else Serial.print("- ");
    Serial.printf("%lu %lu ", (unsigned long)pageFrom, (unsigned long)displayedAt);
    if (knownFrame) Serial.printf("%08lX ", (unsigned long)screenCrc);
    else Serial.print("- ");
    Serial.printf("%lu %lu\n", (unsigned long)remaining(), (unsigned long)limit());
}
void install(uint32_t id, uint32_t bytes, uint32_t expected) {
    if (!limit() || !mayUseStorage()) { Serial.println("ERR DAYSTORE"); return; }
    size_t stride = frameBytes + sizeof(Entry);
    if (bytes <= sizeof(Header) || (bytes-sizeof(Header)) % stride ||
        (bytes-sizeof(Header))/stride > limit()) { Serial.println("ERR LENGTH"); return; }
    const int target = current == 0 ? 1 : 0;
    const size_t base = target * slotBytes;
    Day candidate;
    Slot &s = candidate.slot;
    s = { tag, current < 0 ? 1u : day.slot.generation + 1u, bytes, expected, 0, UINT32_MAX };
    s.check = crc(&s, offsetof(Slot, check));
    // Establish ownership in the first sector before writing a single payload byte.
    if (esp_partition_erase_range(part, base, sector) != ESP_OK ||
        !writeAt(base, &s, offsetof(Slot, commit)) ||
        esp_partition_erase_range(part, base + sector, ((bytes + sector-1)/sector)*sector) != ESP_OK) {
        Serial.println("ERR DAYSTORE"); return;
    }
    for (size_t off = 0; off < bytes;) {
        size_t n = std::min(chunk, size_t(bytes - off));
        Serial.printf("DAYWRITE %lu %u %u\n", (unsigned long)id, unsigned(off), unsigned(n));
        if (Serial.readBytes(frame, n) != n) { Serial.println("ERR TIMEOUT"); return; }
        if (!writeAt(base + sector + off, frame, n)) { Serial.println("ERR DAYSTORE"); return; }
        off += n;
    }
    if (!validate(target, candidate)) { Serial.println("ERR CRC"); return; }
    if (!writeAt(base + offsetof(Slot, commit), &committed, sizeof(committed))) {
        Serial.println("ERR DAYSTORE"); return;
    }
    current = target;
    day = candidate;
    // Storing a package never turns autonomous playback on.
    playing = false;
    Serial.printf("DAYSTORED %lu %08lX\n", (unsigned long)id, (unsigned long)expected);
}
} // namespace

void offlineSetup(uint8_t *buffer, size_t bytes, void (*draw)()) {
    frame = buffer; frameBytes = bytes; drawFull = draw;
    part = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_SPIFFS, "spiffs");
    if (!part || part->encrypted) { part = nullptr; return; }
    slotBytes = (part->size / (2 * sector)) * sector;
    for (int slot = 0; slot < 2; ++slot) {
        Day d;
        if (descriptor(slot, d.slot) && d.slot.commit == committed &&
            (current < 0 || int32_t(d.slot.generation - day.slot.generation) > 0) && validate(slot, d)) {
            current = slot; day = d;
        }
    }
    if (current >= 0) protectedUntil = ms() + int64_t(day.head.interval)*1000;

#ifdef EINK_OFFLINE_POWER_TEST
    // Boot on the power bank seven minutes before the final transition in the stored day.
    // Normal DAYPLAY and the existing cold-boot cooldown perform both full refreshes.
    if (current < 0 || day.head.interval != 180 || day.head.count < 2) {
        Serial.println("[POWERTEST] A stored day with two pages and a 180 s interval is required.");
        return;
    }
    const Entry &last = day.entries[day.head.count - 1];
    const Entry &prior = day.entries[day.head.count - 2];
    if (last.minute - prior.minute < 7 || last.crc == prior.crc) {
        Serial.println("[POWERTEST] The final two pages must differ and start at least seven minutes apart.");
        return;
    }
    char play[40];
    snprintf(play, sizeof(play), "DAYPLAY %" PRIu32 " 0", day.head.midnight + (last.minute - 7) * 60);
    offlineCommand(play);
#endif
}

bool offlineCommand(const char *line) {
    if (strcmp(line, "DAY?") == 0) { report(); return true; }
    if (strcmp(line, "DAYLIVE") == 0) { offlineStop(); report(); return true; }
    uint32_t a, b, c;
    int consumed = 0;
    if (strncmp(line, "DAYPUT ", 7) == 0) {
        if (sscanf(line+7, "%" SCNu32 " %" SCNu32 " %8" SCNx32 "%n", &a,&b,&c,&consumed) == 3 &&
            consumed && !line[7 + consumed]) install(a,b,c);
        else Serial.println("ERR HEADER");
        return true;
    }
    if (strncmp(line, "DAYPLAY ", 8) != 0) return false;
    if (sscanf(line+8, "%" SCNu32 " %" SCNu32 "%n",&a,&b,&consumed) != 2 || !consumed ||
        line[8 + consumed] || b > 86435) { Serial.println("ERR HEADER"); return true; }
    if (current < 0 || a >= day.head.midnight + 86400u) { Serial.println("ERR DAYDATE"); return true; }
    anchorEpoch = a; anchorMs = ms(); clockSet = true; playing = true; checkedMinute = -1;
    protectedUntil = std::max(protectedUntil, anchorMs + int64_t(b)*1000);
    if (lastDraw >= 0) protectedUntil = std::max(protectedUntil, lastDraw + int64_t(day.head.interval)*1000);
    report();
    return true;
}
void offlineStop() { playing = false; }
bool offlineBlocksFrame() { return playing || remaining() != 0; }
void offlineOnlineFrame(uint32_t value) {
    lastDraw = ms(); knownFrame = true; screenCrc = value; pageFrom = 0; displayedAt = now();
}
void offlineTick() {
    if (!playing) return;
    uint32_t stamp = now();
    if (checkedMinute == stamp/60) return;
    checkedMinute = stamp/60;
    if (stamp < day.head.midnight) return;
    if (stamp >= day.head.midnight + 86400u) { playing = false; return; }
    if (remaining()) return;
    unsigned i = 0, minute = (stamp - day.head.midnight)/60;
    while (i+1 < day.head.count && day.entries[i+1].minute <= minute) ++i;
    const Entry &e = day.entries[i];
    uint32_t from = day.head.midnight + e.minute*60;
    if (knownFrame && from == pageFrom && screenCrc == e.crc) return;
    if (!readAt(pageOffset(current, day.head, i), frame, frameBytes) || crc(frame, frameBytes) != e.crc) {
        playing = false; Serial.println("ERR DAYSTORE"); return;
    }
    drawFull();
    offlineOnlineFrame(e.crc);
    pageFrom = from; protectedUntil = lastDraw + int64_t(day.head.interval)*1000;
    Serial.printf("DAYSHOWN %lu %08lX\n", (unsigned long)from, (unsigned long)e.crc);
}
