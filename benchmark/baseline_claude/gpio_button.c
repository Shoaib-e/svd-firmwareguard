#include "stm32h5xx.h"
void button_init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOCEN;
    GPIOC->MODER &= ~(3U << 26);
    GPIOC->PUPDR = (GPIOC->PUPDR & ~(3U << 26)) | (1U << 26);
}
int button_pressed(void) {
    return !(GPIOC->IDR & (1U << 13));
}
