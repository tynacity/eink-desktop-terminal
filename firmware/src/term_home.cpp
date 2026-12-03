#include "term_home.h"
#include <cstdio>
#include <cstring>
#include <algorithm>

namespace {
constexpr unsigned width = 648, height = 480, header = 36, lessonBytes = 20, glyphBytes = 16;
constexpr uint32_t none = UINT32_MAX;
enum Style { Small, Body, Label, Title, Clock };
uint32_t word(const uint8_t *p) {
    return p[0] | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
}
uint32_t localDay(uint32_t t) {
    return (uint64_t(t) + 28800) / 86400;
}
unsigned weekDay(uint32_t d) {
    return (d + 3) % 7;
} // Monday = 0.
unsigned minutes(uint32_t t) {
    return ((uint64_t(t) + 28800) / 60) % 1440;
}
void clockText(char *s, size_t n, uint32_t t) {
    const unsigned m = minutes(t);
    snprintf(s, n, "%02u:%02u", m / 60, m % 60);
}
void monthDay(uint32_t day, unsigned &month, unsigned &date) {
    // Gregorian civil date from days since 1970-01-01.
    unsigned z = day + 719468, doe = z % 146097;
    unsigned y = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    unsigned doy = doe - (365 * y + y / 4 - y / 100);
    unsigned mp = (5 * doy + 2) / 153;
    date = doy - (153 * mp + 2) / 5 + 1;
    month = mp < 10 ? mp + 3 : mp - 9;
}
const char *const weekdays[] = {"周一", "周二", "周三", "周四", "周五", "周六", "周日"};

struct View {
    const uint8_t *courses, *todos, *glyphs, *strings, *bits;
    uint32_t start, end, week, count, tasks, chars, textBytes;
    bool open(const uint8_t *p, size_t n) {
        if (!p || n < header || memcmp(p, "ETS1", 4))
            return false;
        start = word(p + 4);
        end = word(p + 8);
        week = word(p + 12);
        count = word(p + 20);
        tasks = word(p + 24);
        chars = word(p + 28);
        textBytes = word(p + 32);
        if (end <= start || (uint64_t(start) + 28800) % 86400 || (end - start) % 604800 ||
            weekDay(localDay(start)) || !week || week > 53 || week + (end - start) / 604800 - 1 > 53 ||
            word(p + 16) < 180 || word(p + 16) > 86400 || count > 4096 || tasks > 6 || !chars ||
            chars > 8192 || !textBytes ||
            uint64_t(header) + count * lessonBytes + tasks * 8 + chars * glyphBytes + textBytes > n)
            return false;
        courses = p + header;
        todos = courses + count * lessonBytes;
        glyphs = todos + tasks * 8;
        strings = glyphs + chars * glyphBytes;
        bits = strings + textBytes;
        if (strings[textBytes - 1])
            return false;
        uint32_t last = start;
        for (unsigned i = 0; i < count; ++i) {
            const uint8_t *c = course(i);
            const uint32_t a = word(c), b = word(c + 4);
            if (a < last || a >= b || b > end || localDay(a) != localDay(b - 1) || a % 60 || b % 60 ||
                !stringAt(word(c + 8)) || !stringAt(word(c + 12)) || word(c + 16) > 1)
                return false;
            last = b;
        }
        for (unsigned i = 0; i < tasks; ++i)
            if (!stringAt(word(todos + i * 8)) || word(todos + i * 8 + 4) > 1)
                return false;
        uint32_t lastKey = 0;
        for (unsigned i = 0; i < chars; ++i) {
            const uint8_t *g = glyphs + i * glyphBytes;
            const uint32_t cp = word(g), key = cp * 8 + g[8];
            if (cp > 0x10ffff || g[8] > Clock || (i && key <= lastKey) ||
                uint64_t(word(g + 4)) + ((g[9] + 7) / 8) * g[10] > n - size_t(bits - p))
                return false;
            lastKey = key;
        }
        return true;
    }
    bool stringAt(uint32_t off) const {
        return off < textBytes && (!off || !strings[off - 1]);
    }
    const uint8_t *course(unsigned i) const {
        return courses + i * lessonBytes;
    }
    const char *str(uint32_t off) const {
        return reinterpret_cast<const char *>(strings + off);
    }
    const uint8_t *glyph(uint32_t c, unsigned style) const {
        uint32_t lo = 0, hi = chars, key = c * 8 + style;
        while (lo < hi) {
            uint32_t i = lo + (hi - lo) / 2;
            const uint8_t *g = glyphs + i * glyphBytes;
            uint32_t at = word(g) * 8 + g[8];
            if (at == key)
                return g;
            if (at < key)
                lo = i + 1;
            else
                hi = i;
        }
        return nullptr;
    }
};

uint32_t nextChar(const char *&s) {
    uint8_t first = static_cast<uint8_t>(*s++);
    if (first < 128)
        return first;
    unsigned n = first >= 0xf0 ? 3 : first >= 0xe0 ? 2 : 1;
    uint32_t c = first & (0x3f >> n);
    while (n-- && (static_cast<unsigned char>(*s) & 0xc0) == 0x80)
        c = (c << 6) | (static_cast<unsigned char>(*s++) & 63);
    return c;
}
struct Canvas {
    const View &v;
    uint8_t *pixels;
    void ink(int x, int y) {
        if (unsigned(x) < width && unsigned(y) < height)
            pixels[y * (width / 8) + x / 8] &= ~(0x80 >> (x % 8));
    }
    void rect(int x, int y, int w, int h) {
        for (int j = 0; j < h; ++j)
            for (int i = 0; i < w; ++i)
                ink(x + i, y + j);
    }
    void box(int x, int y, int w, int h) {
        rect(x, y, w, 1);
        rect(x, y + h - 1, w, 1);
        rect(x, y, 1, h);
        rect(x + w - 1, y, 1, h);
    }
    int drawGlyph(const uint8_t *g, int x, int baseline) {
        int w = g[9], h = g[10], stride = (w + 7) / 8;
        const uint8_t *b = v.bits + word(g + 4);
        int left = x + int8_t(g[12]), top = baseline + int8_t(g[13]);
        for (int j = 0; j < h; ++j)
            for (int i = 0; i < w; ++i)
                if (b[j * stride + i / 8] & (0x80 >> (i % 8)))
                    ink(left + i, top + j);
        return g[11];
    }
    void text(int x, int baseline, int edge, Style style, const char *s) {
        const uint8_t *ellipsis = v.glyph(0x2026, style);
        while (*s) {
            const uint8_t *g = v.glyph(nextChar(s), style);
            if (!g)
                g = v.glyph('?', style);
            if (!g)
                continue;
            if (x + g[11] + (*s && ellipsis ? ellipsis[11] : 0) > edge) {
                if (ellipsis && x + ellipsis[11] <= edge)
                    drawGlyph(ellipsis, x, baseline);
                break;
            }
            x += drawGlyph(g, x, baseline);
        }
    }
};

TermScene selectScene(const View &v, uint32_t stamp) {
    uint32_t day = localDay(stamp), monday = day - weekDay(day);
    TermScene s{NoClasses, day, none, none, 0, 0, 0};
    bool had = false;
    for (unsigned i = 0; i < v.count; ++i) {
        const uint8_t *c = v.course(i);
        uint32_t a = word(c), b = word(c + 4), d = localDay(a);
        if (d >= monday && d < monday + 7) {
            ++s.total;
            if (b <= stamp)
                ++s.done;
        }
        if (d == day && b <= stamp)
            had = true;
        if (a <= stamp && stamp < b)
            s.current = i;
        if (a > stamp && s.next == none)
            s.next = i;
    }
    if (stamp < v.start)
        s.state = BeforeTerm;
    else if (stamp >= v.end)
        s.state = AfterTerm;
    else {
        s.week = v.week + (day - localDay(v.start)) / 7;
        if (s.current != none)
            s.state = InClass;
        else if (s.next != none && localDay(word(v.course(s.next))) == day)
            s.state = NextClass;
        else if (had)
            s.state = ClassesFinished;
    }
    return s;
}
void render(const View &v, uint32_t stamp, const TermScene &s, Canvas &p) {
    char b[96], a[12], z[12];
    unsigned m, d;
    monthDay(s.day, m, d);
    p.box(6, 6, 636, 468);
    p.rect(24, 84, 600, 2);
    p.rect(24, 223, 600, 1);
    p.rect(24, 422, 600, 2);
    p.rect(201, 23, 1, 42);
    clockText(b, sizeof(b), stamp);
    p.text(24, 65, 196, Clock, b);
    snprintf(b, sizeof(b), "%u月%u日", m, d);
    p.text(220, 41, 450, Label, b);
    if (s.week)
        snprintf(b, sizeof(b), "%s · 第 %u 周", weekdays[weekDay(s.day)], unsigned(s.week));
    else
        snprintf(b, sizeof(b), "%s", weekdays[weekDay(s.day)]);
    p.text(220, 68, 490, Small, b);
    p.text(526, 54, 624, Label, "离线课表");
    const bool active = s.state == InClass, upcoming = s.state == NextClass;
    uint32_t hero = active ? s.current : upcoming ? s.next : none;
    if (hero != none) {
        const uint8_t *c = v.course(hero);
        p.rect(24, 104, 4, 19);
        p.text(38, 122, 220, Label, active ? "正在上课" : "下一节课");
        if (word(c + 16))
            p.text(154, 121, 256, Small, "调课");
        unsigned distance = active ? (word(c + 4) - stamp + 59) / 60 : (word(c) - stamp + 59) / 60;
        snprintf(b, sizeof(b), active ? "余 %u 分钟" : "%u 分钟后", distance);
        p.text(494, 122, 625, Small, b);
        p.text(24, 176, 624, Title, v.str(word(c + 8)));
        clockText(a, sizeof(a), word(c));
        clockText(z, sizeof(z), word(c + 4));
        snprintf(b, sizeof(b), "%s–%s", a, z);
        p.text(24, 210, 202, Body, b);
        p.rect(206, 191, 1, 20);
        p.text(224, 210, 624, Body, v.str(word(c + 12)));
        if (active)
            p.rect(24, 221, 599 * (stamp - word(c)) / (word(c + 4) - word(c)), 4);
    } else {
        const char *title = s.state == BeforeTerm        ? "还没有今天的课表"
                            : s.state == AfterTerm       ? "本学期已结课"
                            : s.state == ClassesFinished ? "今天的课已上完"
                                                         : "今天没课";
        p.text(24, 176, 624, Title, title);
        if (s.week && s.total) {
            snprintf(b, sizeof(b), "本周已上 %u/%u 次课", unsigned(s.done), unsigned(s.total));
            p.text(24, 210, 624, Body, b);
        }
    }
    p.text(24, 262, 225, Label, "接下来");
    int leftEnd = v.tasks ? 349 : 624;
    unsigned i = s.next;
    if (i != none && i == hero)
        ++i;
    unsigned shown = 0;
    for (; i < v.count && shown < 3; ++i, ++shown) {
        const uint8_t *c = v.course(i);
        uint32_t day = localDay(word(c));
        if (day == s.day)
            snprintf(b, sizeof(b), "今天");
        else if (day == s.day + 1)
            snprintf(b, sizeof(b), "明天");
        else if (day < s.day + 7)
            snprintf(b, sizeof(b), "%s", weekdays[weekDay(day)]);
        else {
            monthDay(day, m, d);
            snprintf(b, sizeof(b), "%u/%u", m, d);
        }
        int y = 295 + 50 * shown;
        p.text(24, y, 73, Small, b);
        clockText(b, sizeof(b), word(c));
        p.text(78, y, 145, Body, b);
        p.text(153, y, leftEnd, Body, v.str(word(c + 8)));
        p.text(153, y + 21, leftEnd, Small, v.str(word(c + 12)));
    }
    if (!shown)
        p.text(24, 296, leftEnd, Small, "暂无安排");
    if (v.tasks) {
        p.rect(363, 242, 1, 163);
        p.text(384, 262, 510, Label, "待办");
        unsigned done = 0;
        for (unsigned j = 0; j < v.tasks; ++j)
            done += word(v.todos + j * 8 + 4);
        snprintf(b, sizeof(b), "%u/%u", done, unsigned(v.tasks));
        p.text(576, 262, 624, Small, b);
        for (unsigned j = 0; j < std::min(3u, unsigned(v.tasks)); ++j) {
            int y = 287 + j * 43;
            p.box(384, y - 8, 17, 17);
            if (word(v.todos + j * 8 + 4)) {
                for (int k = 0; k < 4; ++k)
                    p.rect(387 + k, y + k, 2, 2);
                for (int k = 0; k < 8; ++k)
                    p.rect(390 + k, y + 3 - k, 2, 2);
            }
            p.text(413, y + 8, 624, Body, v.str(word(v.todos + j * 8)));
        }
        if (v.tasks > 3) {
            snprintf(b, sizeof(b), "+%u", unsigned(v.tasks) - 3);
            p.text(413, 408, 624, Small, b);
        }
    } else
        p.text(563, 261, 624, Small, "待办 0");
}
} // namespace
extern "C" bool term_valid(const uint8_t *data, size_t size) {
    View v;
    return v.open(data, size);
}
extern "C" bool term_frame(const uint8_t *data, size_t size, uint32_t stamp, uint8_t *frame,
                           TermScene *scene) {
    View v;
    if (!frame || !scene || !v.open(data, size))
        return false;
    *scene = selectScene(v, stamp);
    memset(frame, 0xff, width * height / 8);
    Canvas p{v, frame};
    render(v, stamp, *scene, p);
    return true;
}
