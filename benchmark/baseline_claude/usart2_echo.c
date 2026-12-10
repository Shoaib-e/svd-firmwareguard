#include "stm32h5xx.h"
void uart_init(void) {
    RCC->AHB2ENR  |= RCC_AHB2ENR_GPIOAEN;
    RCC->APB1LENR |= RCC_APB1LENR_USART2EN;
    GPIOA->MODER = (GPIOA->MODER & ~((3U << 4) | (3U << 6))) | (2U << 4) | (2U << 6);
    GPIOA->AFR[0] |= (7U << 8) | (7U << 12);
    USART2->BRR = 32000000U / 115200U;
    USART2->CR1 = USART_CR1_TE | USART_CR1_RE | USART_CR1_UE;
}
int main(void) {
    uart_init();
    for (;;) {
        while (!(USART2->ISR & USART_ISR_RXNE_RXFNE)) {}
        char c = (char)USART2->RDR;
        while (!(USART2->ISR & USART_ISR_TXE_TXFNF)) {}
        USART2->TDR = c;
    }
}
