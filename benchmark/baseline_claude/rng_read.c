#include "stm32h5xx.h"
void rng_init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_RNGEN;
    RNG->CR |= RNG_CR_RNGEN;
}
uint32_t rng_get(void) {
    while (!(RNG->SR & RNG_SR_DRDY)) {}
    return RNG->DR;
}
