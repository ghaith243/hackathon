/**
 * Icône micro, façon application de messagerie : capsule, arc, pied, socle.
 * Dessinée avec des vues simples (aucune bibliothèque d'icônes ni de SVG à installer) : nette à toute taille,
 * identique sur Android, iOS et le web. Décorative : le sens est porté par le libellé d'accessibilité de l'écran.
 */

import { StyleSheet, View } from 'react-native';

type Props = { size: number; color: string };

export function MicGlyph({ size: s, color }: Props) {
  const stroke = Math.max(2, Math.round(s * 0.075));
  return (
    <View style={{ width: s, height: s }} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      {/* Capsule */}
      <View
        style={[
          styles.abs,
          { left: s * 0.3, top: 0, width: s * 0.4, height: s * 0.6, borderRadius: s * 0.2, backgroundColor: color },
        ]}
      />
      {/* Arc en U autour du bas de la capsule */}
      <View
        style={[
          styles.abs,
          {
            left: s * 0.16,
            top: s * 0.3,
            width: s * 0.68,
            height: s * 0.42,
            borderWidth: stroke,
            borderTopWidth: 0,
            borderColor: color,
            borderBottomLeftRadius: s * 0.34,
            borderBottomRightRadius: s * 0.34,
          },
        ]}
      />
      {/* Pied */}
      <View style={[styles.abs, { left: (s - stroke) / 2, top: s * 0.71, width: stroke, height: s * 0.16, backgroundColor: color }]} />
      {/* Socle */}
      <View
        style={[
          styles.abs,
          { left: s * 0.32, top: s * 0.86, width: s * 0.36, height: stroke, borderRadius: stroke, backgroundColor: color },
        ]}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  abs: { position: 'absolute' },
});
