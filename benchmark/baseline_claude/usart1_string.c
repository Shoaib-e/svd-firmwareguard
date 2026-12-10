#include "stm32h5xx.h"
void USART1_Init(void) {
    RCC->AHB2ENR |= RCC_AHB2ENR_GPIOAEN;
    RCC->APB2ENR |= RCC_APB2ENR_USART1EN;
    GPIOA->MODER = (GPIOA->MODER & ~((3U << 18) | (3U << 20))) | (2U << 18) | (2U << 20);
    GPIOA->AFR[1] |= (7U << 4) | (7U << 8);
    USART1->BRR = 32000000U / 9600U;
    USART1->CR1 = USART_CR1_TE | USART_CR1_UE;
}
void USART1_SendString(const char *s) {
    while (*s) {
        while (!(USART1->ISR & USART_ISR_TXE_TXFNF)) {}
        USART1->TDR = *s++;
    }
}
