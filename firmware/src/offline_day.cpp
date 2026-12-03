#include "offline_day.h"
#include "term_home.h"
#include <Arduino.h>
#include <esp_crc.h>
#include <esp_partition.h>
#include <esp_timer.h>
#include <algorithm>
#include <cstring>
#include <cinttypes>
#include <cstdlib>

namespace {
constexpr size_t sector = 4096, maxEntries = 32, chunk = 8192;
constexpr uint32_t tag = 0x314B4E45, format = 0x31594445, committed = 0x59414B4F;
constexpr uint32_t termFormat = 0x31535445;
struct Slot { uint32_t tag, generation, bytes, crc, check, commit; };
struct Header { uint32_t magic, midnight, interval, count; };
struct Entry { uint32_t minute, crc; };
static_assert(sizeof(Slot)==24 && sizeof(Header)==16 && sizeof(Entry)==8, "wire layout");
struct Day { Header head{}; Entry entries[maxEntries]{}; Slot slot{}; uint32_t termEnd = 0; };
const esp_partition_t *part;
size_t slotBytes, frameBytes;
uint8_t *frame;
const uint8_t *previous;
void (*drawFull)();
void (*drawMinute)(bool,uint32_t);
bool (*minuteReady)();
bool termShown = false, lastWasFull = false;
TermScene shownScene{};
Day day;
int current = -1;
bool playing = false, clockSet = false, knownFrame = false, storageChecked = false;
uint32_t anchorEpoch, screenCrc, pageFrom, displayedAt;
int64_t anchorMs, protectedUntil, lastDraw = -1, checkedMinute = -1;
constexpr int64_t linkTimeoutMs = 150000;
int64_t linkUntil = 0;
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
struct Mapping {
    const void *data = nullptr;
    spi_flash_mmap_handle_t handle = 0;
    bool open(int slot, size_t bytes) {
        return esp_partition_mmap(part, slot*slotBytes+sector, bytes, SPI_FLASH_MMAP_DATA, &data, &handle) == ESP_OK;
    }
    const uint8_t *bytes() const { return static_cast<const uint8_t*>(data); }
    ~Mapping() { if (data) spi_flash_munmap(handle); }
};
bool validate(int slot, Day &d) {
    size_t offset = slot * slotBytes + sector;
    Header &h = d.head;
    if (d.slot.bytes < sizeof(h) || d.slot.bytes > slotBytes-sector || !readAt(offset, &h, sizeof(h))) return false;
    if (h.magic == termFormat) {
        Mapping map;
        if (!map.open(slot,d.slot.bytes) || crc(map.data,d.slot.bytes)!=d.slot.crc ||
            !term_valid(map.bytes(),d.slot.bytes)) return false;
        // ETS1 stores end and first week at offsets 8/12, interval and course count at 16/20.
        d.termEnd=h.interval;
        memcpy(&h.interval,map.bytes()+16,4); memcpy(&h.count,map.bytes()+20,4);
        return true;
    }
    if (h.magic != format || h.count == 0 || h.count > limit()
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
void install(uint32_t id, uint32_t bytes, uint32_t expected, bool term, bool sync) {
    if (!limit() || !mayUseStorage()) { Serial.println("ERR DAYSTORE"); return; }
    size_t stride = frameBytes + sizeof(Entry);
    if (bytes <= sizeof(Header) || bytes > slotBytes-sector ||
        (!term && ((bytes-sizeof(Header)) % stride || (bytes-sizeof(Header))/stride > limit()))) {
        Serial.println("ERR LENGTH"); return;
    }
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
    if (!validate(target, candidate) || bool(candidate.termEnd)!=term) { Serial.println("ERR CRC"); return; }
    if (!writeAt(base + offsetof(Slot, commit), &committed, sizeof(committed))) {
        Serial.println("ERR DAYSTORE"); return;
    }
    bool resume = sync && playing && day.termEnd;
    current = target;
    day = candidate;
    // Storing a package never turns autonomous playback on.
    playing = resume;
    if (!sync || !day.termEnd) linkUntil = 0;
    checkedMinute = -1;
    termShown = false;
    Serial.printf("DAYSTORED %lu %08lX\n", (unsigned long)id, (unsigned long)expected);
}
} // namespace

void offlineSetup(uint8_t *buffer, const uint8_t *baseline, size_t bytes, void (*draw)(),
                  void (*minute)(bool,uint32_t), bool (*ready)()) {
    frame = buffer; previous = baseline; frameBytes = bytes; drawFull = draw; drawMinute = minute; minuteReady = ready;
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
    if (current < 0 || day.termEnd || day.head.interval != 180 || day.head.count < 2) {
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
    if (strcmp(line, "LINK?") == 0) {
        const char *mode = linkUntil ? (playing ? "AUTO" : "FOLLOW") : (playing ? "MANUAL" : "OFF");
        int64_t left = std::max<int64_t>(0, linkUntil - ms());
        Serial.printf("LINKSTATE %s %lu\n", mode, (unsigned long)((left + 999) / 1000));
        return true;
    }
    if (strcmp(line, "LINKOFF") == 0) {
        if (linkUntil) offlineStop();
        report();
        return true;
    }
    if (strncmp(line, "LINK ", 5) == 0) {
        const char *epoch = line + 5;
        char *end;
        unsigned long long value = strtoull(epoch, &end, 10);
        if (*epoch < '0' || *epoch > '9' || *end || !value || value > UINT32_MAX) {
            Serial.println("ERR HEADER"); return true;
        }
        if (playing) offlineStop();
        anchorEpoch = static_cast<uint32_t>(value);
        anchorMs = ms();
        clockSet = true;
        linkUntil = day.termEnd ? anchorMs + linkTimeoutMs : 0;
        report();
        return true;
    }
    if (strcmp(line,"TERM?")==0) {
        Serial.printf("TERMSTATE %lu %lu %s %lu\n",(unsigned long)day.termEnd,
                      (unsigned long)(day.termEnd?day.head.count:0),
                      termShown?(lastWasFull?"FULL":"PART"):"NONE",(unsigned long)shownScene.state);
        return true;
    }
    const bool sync = strncmp(line,"TERMSYNC ",9)==0;
    const bool term = sync || strncmp(line,"TERMPUT ",8)==0;
    if (term || strncmp(line, "DAYPUT ", 7) == 0) {
        const char *args = line + (sync ? 9 : term ? 8 : 7);
        if (sscanf(args, "%" SCNu32 " %" SCNu32 " %8" SCNx32 "%n", &a,&b,&c,&consumed) == 3 &&
            consumed && !args[consumed]) install(a,b,c,term,sync);
        else Serial.println("ERR HEADER");
        return true;
    }
    if (strncmp(line, "DAYPLAY ", 8) != 0) return false;
    if (sscanf(line+8, "%" SCNu32 " %" SCNu32 "%n",&a,&b,&consumed) != 2 || !consumed ||
        line[8 + consumed] || b > 86435) { Serial.println("ERR HEADER"); return true; }
    if (current < 0 || (!day.termEnd && a >= day.head.midnight + 86400u)) { Serial.println("ERR DAYDATE"); return true; }
    linkUntil = 0;
    anchorEpoch = a; anchorMs = ms(); clockSet = true; playing = true; checkedMinute = -1;
    protectedUntil = std::max(protectedUntil, anchorMs + int64_t(b)*1000);
    if (lastDraw >= 0) protectedUntil = std::max(protectedUntil, lastDraw + int64_t(day.head.interval)*1000);
    report();
    return true;
}
void offlineStop() {
    if (playing && lastDraw >= 0)
        protectedUntil = std::max(protectedUntil, lastDraw + int64_t(day.head.interval)*1000);
    linkUntil = 0;
    playing = false;
    termShown = false;
}
bool offlineBlocksFrame() { return playing || remaining() != 0; }
void offlineOnlineFrame(uint32_t value) {
    lastDraw = ms(); knownFrame = true; screenCrc = value; pageFrom = 0; displayedAt = now();
}
void offlineTick() {
    if (linkUntil && !playing && ms() >= linkUntil) {
        playing = true;
        const uint32_t stamp = now();
        // Losing the host is a page change. Wait for the next minute tick.
        checkedMinute = stamp % 60 ? int64_t(stamp / 60) : -1;
        termShown = false;
        if (lastDraw >= 0)
            protectedUntil = std::max(protectedUntil, lastDraw + int64_t(day.head.interval)*1000);
    }
    if (!playing) return;
    uint32_t stamp = now();
    if (checkedMinute == stamp/60) return;
    checkedMinute = stamp/60;
    if (day.termEnd) {
        if (lastDraw >= 0 && ms()-lastDraw < 54000) return;
        Mapping map;
        TermScene next{};
        if (!map.open(current,day.slot.bytes) ||
            !term_frame(map.bytes(),day.slot.bytes,stamp-stamp%60,frame,&next)) {
            offlineStop(); Serial.println("ERR DAYSTORE"); return;
        }
        uint32_t check=crc(frame,frameBytes);
        bool full=!termShown || !minuteReady() || next.day!=shownScene.day ||
                  next.state!=shownScene.state || next.current!=shownScene.current || next.next!=shownScene.next;
        if (!full) {
            if (check==screenCrc && memcmp(frame,previous,frameBytes)==0) return;
            size_t changed=0;
            for (size_t i=0;i<frameBytes;++i) changed+=__builtin_popcount(frame[i]^previous[i]);
            full=changed > frameBytes*8*4/100;
        }
        if (full && remaining()) return;
        drawMinute(full,check);
        offlineOnlineFrame(check);
        shownScene=next; termShown=true; lastWasFull=full; pageFrom=stamp-stamp%60;
        if (full) protectedUntil=lastDraw+int64_t(day.head.interval)*1000;
        Serial.printf("TERMSHOWN %lu %08lX %s %lu\n",(unsigned long)pageFrom,
                      (unsigned long)check,full?"FULL":"PART",(unsigned long)next.state);
        return;
    }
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
