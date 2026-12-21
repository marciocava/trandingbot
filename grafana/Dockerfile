# Grafana com a fonte de dados e o painel já configurados (nada para clicar).
# Construído a partir da raiz do repositório, ver docker-compose.yml.
FROM grafana/grafana:13.3.1

COPY grafana/provisioning /etc/grafana/provisioning
# Fora de /var/lib/grafana: o volume de dados esconderia os painéis novos.
COPY grafana/dashboards /etc/grafana/dashboards
