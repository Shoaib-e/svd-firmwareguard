#include "stm32h5xx.h"
int main(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOAEN;
    GPIOA->MODER = (GPIOA->MODER & ~(3U << 10)) | (1U << 10);
    GPIOA->OTYPER &= ~(1U << 5);
    for (;;) {
        GPIOA->ODR ^= (1U << 5);
        for (volatile uint32_t i = 0; i < 500000; i++) {}
    }
}
