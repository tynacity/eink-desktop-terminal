#pragma once
#include <stdint.h>
#include <stddef.h>

// ETS1 is little-endian. The byte buffer may be mapped directly from flash.
enum TermState { BeforeTerm, NextClass, InClass, ClassesFinished, NoClasses, AfterTerm };
struct TermScene {
    uint32_t state, day, current, next, week, done, total;
};
extern "C" {
bool term_valid(const uint8_t *data, size_t size);
// Returns the rendered scene as well as the 648 x 480, MSB-first monochrome frame.
bool term_frame(const uint8_t *data, size_t size, uint32_t stamp, uint8_t *frame, TermScene *scene);
}
