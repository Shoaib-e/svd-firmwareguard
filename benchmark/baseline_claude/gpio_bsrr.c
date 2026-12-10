#include "stm32h5xx.h"
void gpiob0_init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOBEN;
    GPIOB->MODER = (GPIOB->MODER & ~3U) | 1U;
}
void gpiob0_toggle(void) {
    if (GPIOB->ODR & 1U) GPIOB->BSRR = (1U << 16);
    else                 GPIOB->BSRR = 1U;
}
