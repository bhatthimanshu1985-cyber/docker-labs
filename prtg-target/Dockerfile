FROM php:8.3-apache
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
# Do not advertise Apache/PHP versions; no directory listings
RUN echo "expose_php = Off" > /usr/local/etc/php/conf.d/hardening.ini \
 && { echo "ServerTokens Prod"; echo "ServerSignature Off"; \
      echo "<Directory /var/www/html>"; echo "  Options -Indexes"; echo "</Directory>"; } > /etc/apache2/conf-available/hardening.conf \
 && a2enconf hardening
COPY site/ /var/www/html/
COPY push.sh entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/push.sh /usr/local/bin/entrypoint.sh
EXPOSE 80
ENTRYPOINT ["entrypoint.sh"]
CMD ["apache2-foreground"]
